"""Non-promotable evidence for one exact Agent failure. Does not modify the release policy."""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re

try:
    from . import image_policy
    from .security_package_attestation import BACKEND_TREE, PACKAGES, VERSION, command, source_matches
    from .security_public_summary import checked_file
except ImportError:
    import image_policy
    from security_package_attestation import BACKEND_TREE, PACKAGES, VERSION, command, source_matches
    from security_public_summary import checked_file

MANIFEST = "/usr/local/share/tripplanner/restricted-runtime-tools.json"
STATUS = "/var/lib/dpkg/status"
OLD = "acf3301c74494c6af0a08b0013bc3d8b044d5246449037506152acc3ef8beee1"
NEW = "3e3151ddcffae211882da7eb067bfa60133871c8170e57f39caf35d3a8df36fc"
OLD_DB = "4d4cc43173020d425fc33735a28486230a604be95cb8e3cc33644c606faf89e2"
NEW_DB = "b3408aedf7e955095ffeaebe97f536baf5ae4d870f4bf526c2864ce6aeb19850"
REST = "7b32bc75bcb19b20240259798e817faeb5c4cdd9117c59fdfd1553fc11378442"
POLICY_SHA = "14fd999f767af1523d59bb54ba699f897638ca1eba98807eef8cf1f6dc28d76c"
CLASSES = {"not_affected_component_absent": 70, "not_affected_build_configuration": 2}
INSTALL_FIELDS = {"Status", "Conffiles", "Config-Version", "Triggers-Awaited", "Triggers-Pending"}
D = lambda b: hashlib.sha256(b).hexdigest()


def require(test):
    if not test:
        raise ValueError("incomplete or mismatched non-promotion observation")


def fields(stanza):
    result = {}
    previous = None
    for line in stanza.removesuffix(b"\n").split(b"\n"):
        if line[:1] in (b" ", b"\t"):
            require(previous is not None)
            result[previous] += b"\n" + line
        else:
            hit = re.fullmatch(rb"([A-Za-z0-9][A-Za-z0-9-]*):(?: (.*))?", line)
            require(hit is not None)
            previous = hit[1].decode("ascii")
            require(previous not in result)
            result[previous] = hit[2] or b""
    return result


def field_digest(values):
    # No values or unrestricted field names are returned or logged.
    return D(json.dumps({n: D(v) for n, v in values.items()}, sort_keys=True, separators=(",", ":")).encode("ascii"))


def measured_stanzas(raw):
    keep, targets, names = [], {}, set()
    for part in raw.split(b"\n\n"):
        if not part:
            keep.append(part)
            continue
        f = fields(part)
        name = f["Package"].decode("ascii")
        require(name not in names)
        names.add(name)
        if name not in PACKAGES:
            keep.append(part)
            continue
        require(f["Architecture"] == b"amd64" and f["Status"] == b"install ok installed" and f["Version"].decode("ascii") == VERSION)
        controls = {k: v for k, v in f.items() if k not in INSTALL_FIELDS}
        installed = {k: v for k, v in f.items() if k in INSTALL_FIELDS}
        targets[name] = {"stanzaSha256": D(part), "controlFieldsSha256": field_digest(controls),
                         "installedFieldsSha256": field_digest(installed), "controlFields": len(controls),
                         "installedFields": len(installed)}
    require(set(targets) == set(PACKAGES))
    return len(names), len(names) - len(targets), D(b"\n\n".join(keep)), targets


def final_files(mraw, dbraw, evidence):
    require(len(mraw) == 28677 and D(mraw) == NEW and D(dbraw) == NEW_DB)
    require(evidence["file_sha256"][MANIFEST] == NEW and evidence["file_sha256"][STATUS] == NEW_DB)
    require(all(evidence["file_metadata"].get(k) == {"mode":420,"uid":0,"gid":0} for k in (MANIFEST,STATUS)))
    m = json.loads(mraw)
    require(m["package_database_sha256"] == NEW_DB and mraw.count(NEW_DB.encode()) == 1 and
            D(mraw.replace(NEW_DB.encode(), OLD_DB.encode(), 1)) == OLD and m["status"] == "verified_absent" and
            len(m["tools"]) == 52 and len(m["fingerprints"]) == 50 and len(m["removed_entries"]) == 114 and
            m["remaining_entries"] == [] and len(m["unchanged_library_sha256"]) == 7)
    total, retained, rest, targets = measured_stanzas(dbraw)
    require((total, retained, rest) == (87, 84, REST))
    return targets


def conditions(row, inv):
    # Frozen policy bytes constrain the field vocabulary. Refuse future additions rather than ignoring them.
    allowed = {"distribution","release","artifact_type","artifact_versions","requires_dpkg","requires_packages_absent",
               "ids","classification","reason","references","review_record","file_sha256","absent_paths",
               "requires_architecture","manifest_delta_review","artifact_delta_review"}
    require(set(row) <= allowed and row["artifact_type"] == "deb" and row["classification"] in CLASSES)
    require(inv["distribution"] == row["distribution"] and inv["release"] == row["release"] and
            inv["package_manager"] == "dpkg" and inv["architecture"] == row.get("requires_architecture", "amd64"))
    require(all(inv["packages"].get(k) == v for k, v in row["requires_dpkg"].items()) and
            not set(row.get("requires_packages_absent", ())).intersection(inv["packages"]) and
            set(row.get("absent_paths", ())).issubset(inv["absent_paths"]))
    require(row["file_sha256"][MANIFEST] == OLD and inv["file_sha256"][MANIFEST] == NEW and
            all(inv["file_sha256"].get(k) == v for k, v in row["file_sha256"].items() if k != MANIFEST))


def check_unresolved(policy, raw, inv, row):
    image = row["image_id"]
    require(inv["image_id"] == image and raw["source"]["type"] == "image")
    tag = raw["source"]["target"]
    require(tag["userInput"] == image and tag["architecture"] == "amd64" and tag["os"] == "linux")
    require(len(raw["matches"]) == row["all_findings"] == 253 and row["blocking_findings"] == 72)
    expected, found, used = {}, collections.Counter(), set()
    for i, item in enumerate(policy["assessments"]):
        if item.get("file_sha256", {}).get(MANIFEST) != OLD:
            continue
        conditions(item, inv)
        require(not image_policy.bound_assessment_error(policy, item) and not image_policy.apk_assessment_error(policy, item))
        for n, v in item["artifact_versions"].items():
            for a in item["ids"]:
                key = (item["artifact_type"], n, v, a)
                require(key not in expected)
                expected[key] = (i, item["classification"])
    require(len(expected) == 72 and len({i for i, _ in expected.values()}) == 68)
    for match in raw["matches"]:
        part = match["artifact"]
        key = (part.get("type"), part.get("name"), part.get("version"), match["vulnerability"].get("id"))
        if key not in expected:
            continue
        require(key not in used and image_policy.assess(policy, match, inv) is None)
        used.add(key)
        found[expected[key][1]] += 1
    require(used == set(expected) and dict(found) == CLASSES)


def validate(proof):
    require(set(proof) == {"scope","promotionAllowed","imageId","manifestSha256","statusSha256","otherStanzasSha256",
                            "otherStanzas","reviewRows","rawBlockedMatches","targetStanzas"})
    require(proof["scope"] == "failed-original-gate-only" and proof["promotionAllowed"] is False and
            re.fullmatch(r"sha256:[0-9a-f]{64}", proof["imageId"]) and proof["manifestSha256"] == NEW and
            proof["statusSha256"] == NEW_DB and proof["otherStanzasSha256"] == REST)
    require((proof["otherStanzas"], proof["reviewRows"], proof["rawBlockedMatches"]) == (84,68,72))
    require(set(proof["targetStanzas"]) == set(PACKAGES))
    for target in proof["targetStanzas"].values():
        require(set(target) == {"stanzaSha256","controlFieldsSha256","installedFieldsSha256","controlFields","installedFields"})
        require(all(isinstance(target[k], str) and re.fullmatch(r"[0-9a-f]{64}", target[k]) for k in target if k.endswith("Sha256")))
        require(all(type(target[k]) is int and 1 <= target[k] <= 64 for k in ("controlFields","installedFields")))


def optional(root, rev, doc):
    if doc["measurement"] != "reported" or doc["gateOutcome"] != "failure":
        return None
    tree = command(["git","rev-parse","HEAD:backend"], root)
    if not source_matches(os.environ, tree):
        return None
    read = lambda p, n: checked_file(root, p, n)
    row, = json.loads(read("security-reports/image/image-summary.json", 4<<20))["results"]
    if (row.get("scanner"),row.get("status"),row.get("severity_scope"),row.get("all_findings"),row.get("blocking_findings"),
        row.get("unfixed_risk_accepted_findings"),row.get("image_revision_context_verified")) != (
            "grype-image","blocked_findings","all",253,72,0,True):
        return None
    pb = read(".github/security-vendor-remediated.json", 4<<20)
    if D(pb) != POLICY_SHA:
        return None
    image = row["image_id"]
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image) and command(
        ["docker","image","inspect","--format","{{.Id}}","trip-security-agent:"+rev],root) == image and
        command(["docker","image","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}',image],root) == rev)
    inv = json.loads(read("security-reports/image/distribution-inventory.json", 8<<20))
    raw = json.loads(read("security-reports/image/image-vulnerabilities.json", 128<<20))
    check_unresolved(json.loads(pb), raw, inv, row)
    import base64
    # Isolated, networkless read of only two fixed public packaging files. No rescanning, no gate mutation.
    prog = """import base64,json,os,stat
out=[]
for p in ('/usr/local/share/tripplanner/restricted-runtime-tools.json','/var/lib/dpkg/status'):
    with os.fdopen(os.open(p, os.O_RDONLY|os.O_NOFOLLOW), 'rb') as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o644 or info.st_uid!=0 or info.st_gid!=0 or not 0 < info.st_size <= 262144): raise ValueError('unexpected file')
        data=stream.read(262145)
        if len(data) != info.st_size: raise ValueError('incomplete file')
        out.append(base64.b64encode(data).decode('ascii'))
print(json.dumps(out))
"""
    data = command(["docker","run","--rm","--network","none","--read-only","--cap-drop","ALL","--security-opt",
                    "no-new-privileges:true","--memory","96m","--cpus","0.5","--pids-limit","32","--user","65534:65534",
                    "--entrypoint","python",image,"-I","-S","-B","-c",prog],root)
    a, b = json.loads(data)
    targets = final_files(base64.b64decode(a,validate=True),base64.b64decode(b,validate=True), inv)
    proof = {"scope":"failed-original-gate-only","promotionAllowed":False,"imageId":image,"manifestSha256":NEW,
             "statusSha256":NEW_DB,"otherStanzasSha256":REST,"otherStanzas":84,"reviewRows":68,
             "rawBlockedMatches":72,"targetStanzas":targets}
    validate(proof)
    return proof
