"""Non-promotable measurements from the original failed job's already-built image."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

REPO = "WangJinyangX/langchain-trip-planner"
BACKEND_TREE = "b8a227d1a4cb64f447593ab7ed92749dc7c9ced6"
VERSION = "3.5.9-1~deb13u1+trip7"
PACKAGES = ("libssl3t64", "openssl", "openssl-provider-legacy")
FILES = {"libcrypto": "/usr/lib/x86_64-linux-gnu/libcrypto.so.3", "libssl": "/usr/lib/x86_64-linux-gnu/libssl.so.3",
         "legacyProvider": "/usr/lib/x86_64-linux-gnu/ossl-modules/legacy.so"}
for key, name in (("patchList", "patches.sha256"), ("sourceList", "sources.sha256"), ("packageList", "package-sha256.txt"),
                  ("copyright", "DEBIAN-COPYRIGHT")):
    FILES[key] = "/usr/local/share/tripplanner/openssl-backport/" + name

# The only program fed to this isolated container reads fixed public build files and the OS package database.
IN_CONTAINER = """
import hashlib, json, os, subprocess, sys
from pathlib import Path
cfg = json.loads(sys.argv[1])
info = {}
for name in cfg['packages']:
    command = ['dpkg-query','-W','-f=' + chr(36) + '{db:Status-Status} ' + chr(36) + '{Architecture} ' + chr(36) + '{Version}',name]
    actual = subprocess.check_output(command, text=True, timeout=5)
    if actual != 'installed amd64 ' + cfg['version']: raise ValueError('wrong package identity')
for key, name in cfg['files'].items():
    p = Path(name)
    if not p.is_file() or p.stat().st_size > 32*1024*1024: raise ValueError('invalid build file')
    info[key] = hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps({'files':info,'removedCliAbsent':not os.path.lexists('/usr/bin/openssl')}))
"""


def command(argv, cwd, *, data=None, timeout=45):
    return subprocess.run(argv, cwd=cwd, input=data, capture_output=True, check=True,
                          timeout=timeout, text=True).stdout.strip()


def digest(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("invalid digest")
    return value


def source_matches(environment, tree):
    return (environment.get("GITHUB_REPOSITORY") == REPO and environment.get("GITHUB_EVENT_NAME") == "pull_request"
            and environment.get("GITHUB_REF") == "refs/pull/14/merge" and environment.get("BUILD_OUTCOME") == "success"
            and environment.get("GATE_OUTCOME") == "failure" and tree == BACKEND_TREE)


def checked_package(value):
    if set(value) != {"files", "removedCliAbsent"} or value["removedCliAbsent"] is not True or set(value["files"]) != set(FILES):
        raise ValueError("incomplete installed package measurement")
    return {k: digest(value["files"][k]) for k in FILES}


def scan_counts(summary, raw, image):
    rows = summary["results"]
    if len(rows) != 1 or rows[0].get("scanner") != "grype-image" or rows[0].get("image_id") != image:
        raise ValueError("wrong scanner target")
    row = rows[0]
    if row.get("severity_scope") != "all" or row.get("status") not in ("pass", "blocked_findings"):
        raise ValueError("incomplete scan")
    matches = raw["matches"]
    if not isinstance(matches, list) or type(row.get("all_findings")) is not int or len(matches) != row["all_findings"]:
        raise ValueError("inconsistent full scan")
    source = raw.get("source", {})
    target = source.get("target", {})
    if (source.get("type") != "image" or target.get("userInput") != image or target.get("architecture") != "amd64"
            or target.get("os") != "linux" or len(matches) > 1_000_000):
        raise ValueError("invalid image document")
    targeted = {key: 0 for key in PACKAGES}
    own = {key: 0 for key in PACKAGES}
    for m in matches:
        part = m["artifact"]
        name = part["name"]
        if name in own and part.get("version") == VERSION:
            own[name] += 1
            ids = {m["vulnerability"].get("id"), *(a.get("id") for a in m.get("relatedVulnerabilities", []))}
            if "CVE-2026-120664" in ids:
                targeted[name] += 1
    return {"allRawMatches": len(matches), "threePackageRawMatches": own, "vendorAdvisoryMatches": targeted}


def validate_diagnostic(proof):
    keys = {"promotionAllowed", "originalGate", "scope", "imageId", "layerCount", "orderedLayerChainSha256",
            "backendTree", "packageVersion", "architecture", "installedFileSha256", "removedCliAbsent", "counts"}
    if (set(proof) != keys or proof["promotionAllowed"] is not False or proof["originalGate"] != "failed"
            or proof["scope"] != "unadjudicated-same-image-observation" or proof["backendTree"] != BACKEND_TREE
            or proof["packageVersion"] != VERSION or proof["architecture"] != "amd64" or proof["removedCliAbsent"] is not True):
        raise ValueError("unexpected diagnostic envelope")
    if not isinstance(proof["imageId"], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", proof["imageId"]):
        raise ValueError("invalid diagnostic image")
    if type(proof["layerCount"]) is not int or not 1 <= proof["layerCount"] <= 250:
        raise ValueError("invalid diagnostic layer count")
    digest(proof["orderedLayerChainSha256"])
    checked_package({"files": proof["installedFileSha256"], "removedCliAbsent": proof["removedCliAbsent"]})
    counts = proof["counts"]
    if set(counts) != {"allRawMatches", "threePackageRawMatches", "vendorAdvisoryMatches"}:
        raise ValueError("unexpected diagnostic count fields")
    total = counts["allRawMatches"]
    if type(total) is not int or not 0 <= total <= 1_000_000:
        raise ValueError("invalid diagnostic count")
    for field in ("threePackageRawMatches", "vendorAdvisoryMatches"):
        obj = counts[field]
        if set(obj) != set(PACKAGES) or any(type(n) is not int or not 0 <= n <= total for n in obj.values()) or sum(obj.values()) > total:
            raise ValueError("unexpected package count")
    if any(counts["vendorAdvisoryMatches"][k] > counts["threePackageRawMatches"][k] for k in PACKAGES):
        raise ValueError("inconsistent diagnostic package count")


def optional_package_metadata(root, revision, measurement):
    # This persisted audit request cannot apply after this PR closes, in a fork, on another
    # backend tree, or when the real build did not finish. Only original policy-input failure is diagnosed.
    if measurement != "gate-error":
        return None
    tree = command(["git", "rev-parse", "HEAD:backend"], root)
    if not source_matches(os.environ, tree):
        return None
    try:
        from .security_public_summary import checked_file
    except ImportError:
        from security_public_summary import checked_file
    prev = json.loads(checked_file(root, "security-reports/image/image-summary.json", 4 << 20))
    if prev.get("error_type") != "RuntimeError" or not isinstance(prev.get("message"), str):
        return None
    if prev["message"] != "Distribution source binding changed: backend/tests/runtime/test_openssl_security_backport.py":
        return None
    tag = "trip-security-agent:" + revision
    image = command(["docker", "image", "inspect", "--format", "{{.Id}}", tag], root)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("invalid local image identity")
    lab = command(["docker", "image", "inspect", "--format",
                   '{{index .Config.Labels "org.opencontainers.image.revision"}}', image], root)
    if lab != revision:
        raise ValueError("revision label mismatch")
    layers = json.loads(command(["docker", "image", "inspect", "--format", "{{json .RootFS.Layers}}", image], root))
    if not isinstance(layers, list) or not 1 <= len(layers) <= 250 or any(
            not isinstance(v, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in layers):
        raise ValueError("invalid layer chain")
    argv = ["docker", "run", "--rm", "-i", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--memory", "160m", "--cpus", "0.5", "--pids-limit", "48",
            "--user", "65534:65534", "--entrypoint", "python", image, "-B", "-",
            json.dumps({"packages": PACKAGES, "version": VERSION, "files": FILES})]
    actual = checked_package(json.loads(command(argv, root, data=IN_CONTAINER, timeout=60)))
    with tempfile.TemporaryDirectory(prefix="trip-private-observation-", dir=os.environ["RUNNER_TEMP"]) as folder:
        # No policy is applied to this separately labelled raw-count observation, never a passing substitute.
        args = [sys.executable, "tools/security_gate.py", "image", "--all-severities", "--image", image, "--reports", folder]
        result = subprocess.run(args, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1200)
        if result.returncode not in (0, 1):
            raise ValueError("supplemental scan unavailable")
        temp = Path(folder)
        counts = scan_counts(json.loads(checked_file(temp, "image-summary.json", 4 << 20)),
                             json.loads(checked_file(temp, "image-vulnerabilities.json", 128 << 20)), image)
    return {"promotionAllowed": False, "originalGate": "failed", "scope": "unadjudicated-same-image-observation",
            "imageId": image, "layerCount": len(layers),
            "orderedLayerChainSha256": hashlib.sha256(("\n".join(layers) + "\n").encode("ascii")).hexdigest(),
            "backendTree": tree, "packageVersion": VERSION, "architecture": "amd64",
            "installedFileSha256": actual, "removedCliAbsent": True, "counts": counts}
