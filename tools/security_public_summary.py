"""Export a small public-safe receipt, never a scanner report or the workspace."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SUBJECTS = {
    "secrets": {"repository"}, "dependencies": {"lockfiles"},
    "codeql": {"java-kotlin", "javascript-typescript", "python", "actions"},
    "image": {"agent", "backend", "frontend"},
    "runtime-image": {"postgres", "caddy", "prometheus", "alertmanager", "alert-receiver"},
}
SCANNERS = {
    "secrets": {"gitleaks-history", "gitleaks-tracked"},
    "dependencies": {"pip-audit", "npm-audit", "osv-maven"},
    "codeql": {"codeql-policy"}, "image": {"grype-image"}, "runtime-image": {"grype-image"},
}
REPORTS = {
    "secrets": "secrets/secrets-summary.json", "dependencies": "dependencies/dependencies-summary.json",
    "codeql": "codeql/sarif-summary.json", "image": "image/image-summary.json",
    "runtime-image": "runtime-image/image-summary.json",
}
SARIF = {"java-kotlin": "java.sarif", "javascript-typescript": "javascript.sarif",
         "python": "python.sarif", "actions": "actions.sarif"}
COUNTS = ("all_findings", "blocking_findings", "findings", "raw_findings", "unresolved_findings",
          "raw_high_critical_findings", "contextual_not_affected", "not_affected_context_findings",
          "findings_in_scope", "scanned_packages", "resolved_components", "skipped", "unfixed_risk_accepted_findings")
OUTCOMES = {"success", "failure", "skipped", "cancelled"}
STATUSES = {"pass", "pass_contextual", "pass_vendor_policy", "pass_codeql_context", "pass_temporary_risk_acceptance",
            "blocked_findings", "blocked", "error", "tool_error", "invalid_policy", "not_applicable"}


def integer(value):
    if type(value) is not int or not 0 <= value <= 100_000_000:
        raise ValueError("invalid counter")
    return value


def git_id(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("invalid git identity")
    return value


def hex_digest(data):
    return hashlib.sha256(data).hexdigest()


def analyzer_fingerprints(data):
    """Hash complete collections from the real analyzer, not the GitHub alert listing."""
    try:
        from .sarif_rules import resolve_rule
    except ImportError:
        from sarif_rules import resolve_rule
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf8")
    sarif = json.loads(data)
    if sarif.get("version") != "2.1.0" or type(sarif.get("runs")) is not list or len(sarif["runs"]) != 1:
        raise ValueError("expected one complete language job")
    run = sarif["runs"][0]
    tool = run["tool"]
    if tool["driver"]["name"] != "CodeQL" or not isinstance(run.get("results"), list):
        raise ValueError("invalid analyzer input")
    rules, identities = [], set()
    for kind, component in [("driver", tool["driver"]), *(("extension", item) for item in tool.get("extensions", []))]:
        group = component["name"]
        if not isinstance(group, str) or not group or not isinstance(component.get("rules", []), list):
            raise ValueError("invalid component descriptors")
        for rule in component.get("rules", []):
            key = (kind, group, rule["id"])
            if not isinstance(key[-1], str) or not key[-1] or key in identities:
                raise ValueError("ambiguous descriptor")
            identities.add(key)
            rules.append([*key, rule])
    if not rules:
        raise ValueError("missing analyzer rules")
    descriptor_keys = {id(row[-1]): row[:3] for row in rules}
    answers = []
    for result in run["results"]:
        rule = resolve_rule(tool, result)
        # Bind each untouched full result (including flows) to the exact descriptor it resolved to.
        answers.append([descriptor_keys[id(rule)], result])
    if run.get("externalPropertyFileReferences") or sarif.get("inlineExternalProperties"):
        raise ValueError("externalized SARIF requires a separate review")
    # Indexed locations and shared flows belong to the result semantics. A table change
    # must not look like an identical result merely because an index stayed the same.
    tables = {name: run[name] for name in (
        "artifacts", "originalUriBaseIds", "logicalLocations", "addresses", "graphs", "threadFlowLocations",
        "taxonomies", "translations", "policies", "webRequests", "webResponses", "columnKind", "newlineSequences")
        if name in run}
    result_data = {"results": sorted(answers, key=canonical), "tables": tables} if answers else []
    return {"resultCount": len(answers), "ruleCount": len(rules),
            "resultSetSha256": hex_digest(canonical(result_data)),
            "ruleSetSha256": hex_digest(canonical(sorted(rules, key=lambda row: tuple(row[:3]))))}


def validate_fingerprints(data):
    if not isinstance(data, dict) or set(data) != {"resultCount", "ruleCount", "resultSetSha256", "ruleSetSha256"}:
        raise ValueError("unexpected analyzer fields")
    n = integer(data["resultCount"])
    if not integer(data["ruleCount"]):
        raise ValueError("missing analyzer rules")
    for key in ("resultSetSha256", "ruleSetSha256"):
        if type(data[key]) is not str or not re.fullmatch(r"[0-9a-f]{64}", data[key]):
            raise ValueError("unexpected analyzer digest")
    if (n == 0) != (data["resultSetSha256"] == hex_digest(b"[]")):
        raise ValueError("inconsistent empty result digest")


def checked_file(root, relative, limit):
    # Relative names are code-defined. No source-tree or report-directory traversal.
    path = root
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("linked input")
    if not path.exists():
        return None
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()) or path.stat().st_size > limit:
        raise ValueError("invalid receipt input")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("oversized receipt input")
    return data


def gate_counts(kind, value):
    rows = value["results"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(SCANNERS[kind]):
        raise ValueError("invalid result count")
    output, seen = [], set()
    for row in rows:
        scanner, status = row["scanner"], row["status"]
        if scanner not in SCANNERS[kind] or scanner in seen or status not in STATUSES:
            raise ValueError("unknown scanner or status")
        seen.add(scanner)
        output.append({"scanner": scanner, "status": status,
                       "counts": {key: integer(row[key]) for key in COUNTS if key in row}})
    return output


def receipt(root, kind, subject, outcome, source, tree, run, attempt):
    if kind not in SUBJECTS or subject not in SUBJECTS[kind] or outcome not in OUTCOMES:
        raise ValueError("unknown job")
    if outcome == "cancelled":
        raise ValueError("cancelled jobs do not publish receipts")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", run) or not re.fullmatch(r"[1-9][0-9]{0,3}", attempt):
        raise ValueError("invalid run")
    doc = {"schema": 1, "promotionAllowed": False, "kind": kind, "subject": subject, "gateOutcome": outcome,
           "sourceRevision": git_id(source), "sourceTree": git_id(tree), "runId": int(run), "attempt": int(attempt)}
    raw = checked_file(root, "security-reports/" + REPORTS[kind], 4 * 1024 * 1024)
    if raw is None:
        if outcome == "success":
            raise ValueError("successful gate missing its result")
        doc.update(measurement="not-available", checks=[])
    else:
        parsed = json.loads(raw)
        if outcome == "failure" and isinstance(parsed, dict) and parsed.get("status") == "error" and "results" not in parsed:
            doc.update(measurement="gate-error", checks=[], summarySha256=hex_digest(raw))
        else:
            doc.update(measurement="reported", checks=gate_counts(kind, parsed), summarySha256=hex_digest(raw))
    if kind == "codeql":
        actual = checked_file(root, "security-reports/codeql/" + SARIF[subject], 96 * 1024 * 1024)
        if actual is not None:
            doc["analyzerOutputSha256"] = hex_digest(actual)
            doc["analyzerFingerprints"] = analyzer_fingerprints(actual)
        elif outcome == "success":
            raise ValueError("successful CodeQL job missing analyzer output")
    validate_public(doc)
    return doc


def validate_public(doc):
    needed = {"schema", "promotionAllowed", "kind", "subject", "gateOutcome", "sourceRevision",
              "sourceTree", "runId", "attempt", "measurement", "checks"}
    if not needed <= set(doc) <= needed | {"summarySha256", "analyzerOutputSha256", "analyzerFingerprints", "packageDiagnostic", "manifestDiagnostic"}:
        raise ValueError("unexpected public receipt fields")
    kind = doc["kind"]
    if doc["schema"] != 1 or doc["promotionAllowed"] is not False or kind not in SUBJECTS or doc["subject"] not in SUBJECTS[kind]:
        raise ValueError("invalid envelope")
    if doc["gateOutcome"] not in {"success", "failure", "skipped"} or doc["measurement"] not in {"gate-error", "reported", "not-available"}:
        raise ValueError("invalid gate outcome")
    if type(doc["runId"]) is not int or not 0 < doc["runId"] < 10**19 or type(doc["attempt"]) is not int or not 0 < doc["attempt"] < 10000:
        raise ValueError("invalid run identity")
    git_id(doc["sourceRevision"]); git_id(doc["sourceTree"])
    for key in ("summarySha256", "analyzerOutputSha256"):
        if key in doc and (not isinstance(doc[key], str) or not re.fullmatch(r"[0-9a-f]{64}", doc[key])):
            raise ValueError("invalid output digest")
    if "analyzerOutputSha256" in doc and kind != "codeql":
        raise ValueError("unexpected analyzer receipt")
    if ("analyzerOutputSha256" in doc) != ("analyzerFingerprints" in doc):
        raise ValueError("missing analyzer fingerprint")
    if "analyzerFingerprints" in doc:
        validate_fingerprints(doc["analyzerFingerprints"])
    checks = doc["checks"]
    if type(checks) is not list or len(checks) > len(SCANNERS[kind]) or bool(checks) != (doc["measurement"] == "reported"):
        raise ValueError("unexpected checks")
    if len({check["scanner"] for check in checks}) != len(checks):
        raise ValueError("duplicate scanner result")
    if doc["gateOutcome"] == "success" and (
            {check["scanner"] for check in checks} != SCANNERS[kind]
            or any(not (check["status"] == "pass" or check["status"].startswith("pass_")) for check in checks)):
        raise ValueError("incomplete successful scan")
    if doc["measurement"] == "gate-error" and doc["gateOutcome"] != "failure":
        raise ValueError("inconsistent error status")
    if (doc["measurement"] in {"reported", "gate-error"}) != ("summarySha256" in doc):
        raise ValueError("missing or stale summary digest")
    for check in checks:
        if (set(check) != {"scanner", "status", "counts"} or check["scanner"] not in SCANNERS[kind]
                or check["status"] not in STATUSES or not isinstance(check["counts"], dict)
                or not set(check["counts"]) <= set(COUNTS)):
            raise ValueError("unexpected public result fields")
        for v in check["counts"].values():
            integer(v)
    if kind == "codeql" and doc["gateOutcome"] == "success":
        if "analyzerFingerprints" not in doc or checks[0]["counts"].get("all_findings") != doc["analyzerFingerprints"]["resultCount"]:
            raise ValueError("analyzer and policy counts differ")
    if "packageDiagnostic" in doc:
        if kind != "image" or doc["subject"] != "agent" or doc["gateOutcome"] != "failure" or doc["measurement"] != "gate-error":
            raise ValueError("diagnostic not permitted")
        try:
            from .security_package_attestation import validate_diagnostic
        except ImportError:
            from security_package_attestation import validate_diagnostic
        validate_diagnostic(doc["packageDiagnostic"])
    if "manifestDiagnostic" in doc:
        if (kind != "image" or doc["subject"] != "agent" or doc["gateOutcome"] != "failure"
                or doc["measurement"] != "reported" or len(checks) != 1
                or checks[0]["scanner"] != "grype-image" or checks[0]["status"] != "blocked_findings"
                or checks[0]["counts"].get("blocking_findings") != 72 or checks[0]["counts"].get("all_findings") != 253):
            raise ValueError("manifest observation not permitted")
        try:
            from .security_manifest_attestation import validate
        except ImportError:
            from security_manifest_attestation import validate
        validate(doc["manifestDiagnostic"])


def publish(temporary, doc):
    validate_public(doc)
    temporary = Path(temporary)
    if not temporary.is_absolute() or not temporary.is_dir() or temporary.is_symlink():
        raise ValueError("invalid runner temporary directory")
    # A fresh exclusive leaf prevents stale reports and links from becoming upload inputs.
    folder = temporary / "trip-public-security-summary"
    folder.mkdir(mode=0o700, exist_ok=False)
    data = (json.dumps(doc, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")
    if len(data) > 16384:
        raise ValueError("receipt too large")
    with (folder / "summary.json").open("xb") as file:
        file.write(data)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=SUBJECTS)
    parser.add_argument("subject")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    rev = git_id(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip())
    tree = git_id(subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=root, text=True).strip())
    if os.environ["GITHUB_SHA"] != rev:
        raise ValueError("checkout does not match the run")
    doc = receipt(root, args.kind, args.subject, os.environ["GATE_OUTCOME"], rev, tree,
                  os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
    if args.kind == "image" and args.subject == "agent" and os.environ["GATE_OUTCOME"] == "failure":
        try:
            from .security_package_attestation import optional_package_metadata
        except ImportError:
            from security_package_attestation import optional_package_metadata
        extra = optional_package_metadata(root, rev, doc["measurement"])
        if extra is not None:
            doc["packageDiagnostic"] = extra
        if doc["measurement"] == "reported":
            try:
                from .security_manifest_attestation import optional
            except ImportError:
                from security_manifest_attestation import optional
            # The separately generated proof cannot replace the failed gate's own receipt.
            try:
                extra = optional(root, rev, doc)
            except (KeyError, ValueError, OSError, subprocess.SubprocessError, TypeError):
                extra = None
                print("No matching manifest observation; original result retained", file=sys.stderr)
            if extra is not None:
                doc["manifestDiagnostic"] = extra
    publish(os.environ["RUNNER_TEMP"], doc)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("No public security receipt produced: " + type(exc).__name__, file=sys.stderr)
        sys.exit(1)
