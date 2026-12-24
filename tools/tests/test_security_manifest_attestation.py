"""Synthetic non-promotion cases; deliberately never treat a diagnostic as a passing scan."""
import copy
import hashlib
import json
import unittest
from unittest import mock

from tools import security_manifest_attestation as obs
from tools import security_public_summary as public


class ManifestAttestationTests(unittest.TestCase):
    def setUp(self):
        self.image = "sha256:" + "9"*64
        self.row = {"image_id":self.image, "all_findings":253, "blocking_findings":72}
        self.inv = {"image_id":self.image, "package_manager":"dpkg", "architecture":"amd64",
                    "distribution":"debian","release":"13","file_sha256":{obs.MANIFEST:obs.NEW,"/keep":"f"*64},
                    "packages":{},"absent_paths":["/not-installed"]}
        self.policy = {"assessments":[],"schema_version":2,"review_policy":"source_and_artifact_bound","source_bindings":{"review":"a"*64}}
        self.raw = {"source":{"type":"image","target":{"userInput":self.image,"architecture":"amd64","os":"linux"}},"matches":[]}
        for i in range(68):
            n = "fixture" + str(i)
            self.inv["packages"][n] = "1"
            ids = ["fixture-" + str(i)] + (["fixture-extra-" + str(i)] if i < 4 else [])
            self.policy["assessments"].append({"distribution":"debian","release":"13","artifact_type":"deb",
                "artifact_versions":{n:"1"},"requires_dpkg":{n:"1"},"ids":ids,"references":[],"reason":"fixture",
                "classification":"not_affected_component_absent" if i < 66 else "not_affected_build_configuration",
                "file_sha256":{obs.MANIFEST:obs.OLD, "/keep":"f"*64},"absent_paths":["/not-installed"],
                "requires_architecture":"amd64","review_record":"review","requires_packages_absent":["not-installed"]})
            self.raw["matches"].extend({"artifact":{"type":"deb","name":n,"version":"1"},"vulnerability":{"id":a}} for a in ids)
        self.raw["matches"].extend({"artifact":{"type":"placeholder"},"vulnerability":{"id":"placeholder"}} for _ in range(181))

    def run_original_comparison(self):
        obs.check_unresolved(self.policy, self.raw, self.inv, self.row)

    def test_exact_bounded_shape_not_a_pass(self):
        original = copy.deepcopy((self.policy, self.inv, self.row))
        self.run_original_comparison()
        self.assertEqual((self.policy,self.inv,self.row),original)
        self.assertEqual(self.row["blocking_findings"],72)

    def test_wrong_conditions_rejected(self):
        cases = [("architecture","arm64"),("release","12"),("package_manager","apk"),
                 ("absent_paths",[]),("image_id","sha256:"+"4"*64)]
        for key,value in cases:
            with self.subTest(key=key), mock.patch.dict(self.inv,{key:value}), self.assertRaises(ValueError):
                self.run_original_comparison()
        for target, new in [("/keep","e"*64),(obs.MANIFEST,obs.OLD)]:
            with self.subTest(file=target),mock.patch.dict(self.inv["file_sha256"],{target:new}),self.assertRaises(ValueError):
                self.run_original_comparison()
        for name, version in [("fixture0","2"),("not-installed","1")]:
            with self.subTest(pkg=name),mock.patch.dict(self.inv["packages"],{name:version}),self.assertRaises(ValueError):
                self.run_original_comparison()
        with mock.patch.dict(self.policy["assessments"][0],{"unreviewed_new_field":True}),self.assertRaises(ValueError):
            self.run_original_comparison()

    def test_not_an_unmatched_or_duplicate_or_wrong_image_shortcut(self):
        for match in [self.raw["matches"][1], self.raw["matches"][-1]]:
            orig = self.raw["matches"][0]
            self.raw["matches"][0] = match
            with self.assertRaises(ValueError):
                self.run_original_comparison()
            self.raw["matches"][0] = orig
        with mock.patch.dict(self.raw["source"]["target"],{"userInput":"other"}),self.assertRaises(ValueError):
            self.run_original_comparison()
        with mock.patch.dict(self.row,{"blocking_findings":71}),self.assertRaises(ValueError):
            self.run_original_comparison()

    def test_exact_stanzas_unchanged_groups_keep_order(self):
        def item(n):
            return ("Package: "+n+"\nStatus: install ok installed\nArchitecture: amd64\nVersion: "+obs.VERSION+
                    "\nDescription: sample\n continuation").encode()
        rest = [item("mock-%d" % i) for i in range(84)]
        parts = [item(n) for n in obs.PACKAGES]
        db = b"\n\n".join(parts+rest+[b""])
        n,k,d,t=obs.measured_stanzas(db)
        self.assertEqual((n,k,d),(87,84,obs.D(b"\n\n".join(rest+[b""]))))
        self.assertEqual(set(t),set(obs.PACKAGES))
        self.assertNotEqual(d,obs.measured_stanzas(b"\n\n".join(parts+list(reversed(rest))+[b""]))[2])
        self.assertNotEqual(t[obs.PACKAGES[0]]["controlFieldsSha256"],
                            obs.measured_stanzas(db.replace(b"Description: sample",b"Description: other",1))[3][obs.PACKAGES[0]]["controlFieldsSha256"])
        self.assertNotEqual(t[obs.PACKAGES[0]]["installedFieldsSha256"],
                            obs.measured_stanzas(db.replace(b"Architecture: amd64",b"Conffiles: path\nArchitecture: amd64",1))[3][obs.PACKAGES[0]]["installedFieldsSha256"])
        for bad in [db.replace(b"install ok installed",b"deinstall ok config-files",1),
                    db.replace(b"Architecture: amd64",b"Architecture: arm64",1),
                    db.replace(obs.VERSION.encode(),b"0",1), db+b"\n\n"+parts[0]]:
            with self.subTest(length=len(bad)),self.assertRaises(ValueError):
                obs.measured_stanzas(bad)

    def test_untrusted_fields_never_emitted(self):
        with self.assertRaises(ValueError): obs.fields(b"Package: x\nPackage: y")
        with self.assertRaises(ValueError): obs.fields(b" not-a-field")
        proof = {"scope":"failed-original-gate-only","promotionAllowed":False,"imageId":self.image,
                 "manifestSha256":obs.NEW,"statusSha256":obs.NEW_DB,"otherStanzasSha256":obs.REST,"otherStanzas":84,
                 "reviewRows":68,"rawBlockedMatches":72,"targetStanzas":{n:{"stanzaSha256":"d"*64,
                 "controlFieldsSha256":"e"*64,"installedFieldsSha256":"f"*64,"controlFields":12,
                 "installedFields":1} for n in obs.PACKAGES}}
        obs.validate(proof)
        for changes in ({"promotionAllowed":True},{"raw":"not allowed"},{"statusSha256":"secret"},{"reviewRows":67}):
            with mock.patch.dict(proof,changes),self.assertRaises(ValueError): obs.validate(proof)
        with mock.patch.dict(proof["targetStanzas"][obs.PACKAGES[0]], {"raw":"wrong"}),self.assertRaises(ValueError):
            obs.validate(proof)
        doc={"schema":1,"promotionAllowed":False,"kind":"image","subject":"agent","gateOutcome":"failure",
             "sourceRevision":"1"*40,"sourceTree":"2"*40,"runId":1,"attempt":1,"measurement":"reported",
             "summarySha256":"3"*64,"checks":[{"scanner":"grype-image","status":"blocked_findings",
             "counts":{"all_findings":253,"blocking_findings":72}}],"manifestDiagnostic":proof}
        public.validate_public(doc)
        for changes in ({"subject":"backend"},{"gateOutcome":"success"},{"measurement":"gate-error"}):
            with mock.patch.dict(doc,changes),self.assertRaises(ValueError): public.validate_public(doc)

    def test_replacing_only_the_database_hash_restores_original_manifest_bytes(self):
        parts=[("Package: "+n+"\nStatus: install ok installed\nArchitecture: amd64\nVersion: "+obs.VERSION).encode()
               for n in tuple(obs.PACKAGES)+tuple("mock-%d"%i for i in range(84))]
        db=b"\n\n".join(parts+[b""])
        newdb=obs.D(db); olddb="b"*64
        n,k,rest,expected=obs.measured_stanzas(db)
        m={"package_database_sha256":newdb,"status":"verified_absent","tools":["t"]*52,"fingerprints":["f"]*50,
           "removed_entries":["r"]*114,"remaining_entries":[],"unchanged_library_sha256":{str(i):"c"*64 for i in range(7)},
           "limits":""}
        serialize=lambda v:(json.dumps(v,indent=2)+"\n").encode()
        m["limits"]="."*(28677-len(serialize(m)))
        raw=serialize(m); old=raw.replace(newdb.encode(),olddb.encode())
        inv={"file_sha256":{obs.MANIFEST:obs.D(raw),obs.STATUS:newdb},
             "file_metadata":{p:{"mode":420,"uid":0,"gid":0} for p in (obs.MANIFEST,obs.STATUS)}}
        with mock.patch.multiple(obs,NEW=obs.D(raw),OLD=obs.D(old),OLD_DB=olddb,NEW_DB=newdb,REST=rest):
            self.assertEqual(obs.final_files(raw,db,inv),expected)
            for mraw,dbraw in ((raw.replace(b"verified_absent",b"other_condition"),db),
                               (raw,db.replace(b"mock-17",b"mock-18",1))):
                with self.assertRaises(ValueError): obs.final_files(mraw,dbraw,inv)
            with mock.patch.dict(inv["file_sha256"],{obs.MANIFEST:"8"*64}),self.assertRaises(ValueError):
                obs.final_files(raw,db,inv)
            with mock.patch.dict(inv["file_metadata"][obs.STATUS],{"mode":438}),self.assertRaises(ValueError):
                obs.final_files(raw,db,inv)
        with mock.patch.multiple(obs,NEW=obs.D(raw),OLD=obs.D(old),OLD_DB=olddb,NEW_DB=newdb,REST="5"*64),self.assertRaises(ValueError):
            obs.final_files(raw,db,inv)

    def test_other_measurements_make_no_docker_calls(self):
        for doc in [{"gateOutcome":"success","measurement":"reported"},{"gateOutcome":"failure","measurement":"gate-error"},
                    {"gateOutcome":"cancelled","measurement":"reported"}]:
            with mock.patch.object(obs,"command",side_effect=AssertionError("unexpected invocation")):
                self.assertIsNone(obs.optional(None,"a"*40,doc))
        with mock.patch.object(obs,"command",return_value=obs.BACKEND_TREE),mock.patch.dict(obs.os.environ,{},clear=True):
            self.assertIsNone(obs.optional(None,"a"*40,{"gateOutcome":"failure","measurement":"reported"}))
