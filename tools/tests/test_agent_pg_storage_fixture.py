"""Pure contracts for standard CI's own isolated PostgreSQL test resource."""
import copy
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools.operations import agent_pg_storage_fixture as fixture
from tools.operations import agent_pg_backup_fixture as ownership


class StandardPgFixtureContracts(unittest.TestCase):
    def setUp(self):
        self.rev = "a" * 40
        self.env = {"GITHUB_REPOSITORY":"WangJinyangX/langchain-trip-planner",
                    "RUNNER_ENVIRONMENT":"github-hosted","GITHUB_EVENT_NAME":"push",
                    "GITHUB_REF":"refs/heads/main","GITHUB_SHA":self.rev,
                    "GITHUB_RUN_ID":"100","GITHUB_RUN_ATTEMPT":"1"}

    def test_postgres_password_is_only_passed_via_child_environment(self):
        with patch.dict(os.environ, {"POSTGRES_PASSWORD": "outer"}), patch.object(fixture, "run") as docker:
            fixture.start_postgres(["-d"], "image", "trip", "synthetic-value")
            argv = docker.call_args.args[0]
            self.assertEqual(argv[-3:], ["--env", "POSTGRES_PASSWORD", "image"])
            self.assertNotIn("synthetic-value", " ".join(argv))
            self.assertNotIn("--env-file", argv)
            self.assertEqual(docker.call_args.kwargs["env"]["POSTGRES_PASSWORD"], "synthetic-value")
            self.assertEqual(os.environ["POSTGRES_PASSWORD"], "outer")

    def test_standard_current_source_only_and_pr_merge_source(self):
        for event in ({}, {"GITHUB_EVENT_NAME":"pull_request","GITHUB_BASE_REF":"main","GITHUB_REF":"refs/pull/99/merge"}):
            with self.subTest(event=event), patch.dict(os.environ,{**self.env,**event},clear=True), \
                 patch.object(fixture,"run",side_effect=[SimpleNamespace(stdout=self.rev.encode()),SimpleNamespace(returncode=0,stdout=("\n".join(sorted(fixture.TRACKED_FIXTURE_INPUTS))+"\n").encode()),SimpleNamespace(returncode=0)]) as run:
                self.assertEqual(fixture.guard(),self.rev)
                self.assertEqual(run.call_count,3)

    def test_unauthorized_host_event_or_source_stops_before_docker(self):
        for change in ({"GITHUB_REPOSITORY":"someone/other"},{"RUNNER_ENVIRONMENT":"self-hosted"},
                       {"GITHUB_REF":"refs/heads/other"},{"GITHUB_EVENT_NAME":"workflow_dispatch"},
                       {"GITHUB_EVENT_NAME":"pull_request","GITHUB_REF":"refs/pull/1/merge","GITHUB_BASE_REF":"other"}):
            with self.subTest(change=change), patch.dict(os.environ,{**self.env,**change},clear=True), \
                 patch.object(fixture,"run") as run:
                with self.assertRaises(RuntimeError):fixture.guard()
                run.assert_not_called()
        with patch.dict(os.environ,self.env,clear=True), patch.object(fixture,"run",return_value=SimpleNamespace(stdout=b"b"*40)) as run:
            with self.assertRaisesRegex(RuntimeError,"source revision"):fixture.guard()
            self.assertEqual(run.call_count,1)
        with patch.dict(os.environ,self.env,clear=True),patch.object(fixture,"run",side_effect=[SimpleNamespace(stdout=self.rev.encode()),SimpleNamespace(returncode=0,stdout=b"unexpected.py\n")]) as run:
            with self.assertRaisesRegex(RuntimeError,"must be tracked"):fixture.guard()
            self.assertEqual(run.call_count,2)
        with patch.dict(os.environ,self.env,clear=True),patch.object(fixture,"run",side_effect=[SimpleNamespace(stdout=self.rev.encode()),SimpleNamespace(returncode=0,stdout=("\n".join(sorted(fixture.TRACKED_FIXTURE_INPUTS))+"\n").encode()),SimpleNamespace(returncode=1)]) as run:
            with self.assertRaisesRegex(RuntimeError,"source differs"):fixture.guard()
            self.assertEqual(run.call_count,3)

    def private_inspection(self):
        name='own-fixture'; network='own-fixture-net'; nid='b'*64; cid='c'*64; image='sha256:'+'d'*64; run_id='100-1'
        container={"Id":cid,"Name":"/"+name,"Image":image,"Config":{"Labels":{"io.tripplanner.synthetic-run":run_id}},
                   "HostConfig":{"NetworkMode":network,"PortBindings":{}},"NetworkSettings":{"Ports":{"5432/tcp":None},
                   "Networks":{network:{"NetworkID":nid,"IPAddress":"10.23.45.2"}}}}
        net={"Id":nid,"Name":network,"Internal":True,"Labels":{"io.tripplanner.synthetic-run":run_id},
             "Containers":{cid:{"IPv4Address":"10.23.45.2/24"}},"IPAM":{"Config":[{"Subnet":"10.23.45.0/24"}]}}
        return container,net,(nid,network,run_id,name,image)

    def test_own_only_internal_network_and_no_port_only(self):
        container,net,args=self.private_inspection()
        with patch.object(fixture,"run",return_value=SimpleNamespace(stdout=json.dumps([net]).encode())) as run:
            self.assertEqual(fixture.owned_internal_address(container,*args),'10.23.45.2')
            run.assert_called_once_with(['docker','network','inspect',args[0]])
        for change in ('wrong_image','public_port','wrong_label','extra_network'):
            bad=copy.deepcopy(container)
            if change=='wrong_image':bad['Image']='sha256:'+'e'*64
            elif change=='public_port':bad['NetworkSettings']['Ports']['5432/tcp']=[{'HostIp':'0.0.0.0','HostPort':'15432'}]
            elif change=='wrong_label':bad['Config']['Labels']['io.tripplanner.synthetic-run']='other'
            else:bad['NetworkSettings']['Networks']['other']={}
            with self.subTest(change=change),patch.object(fixture,"run") as run:
                with self.assertRaises(RuntimeError):fixture.owned_internal_address(bad,*args)
                run.assert_not_called()
        for change in ('foreign_member','external_net','wrong_subnet','wrong_identity'):
            bad=copy.deepcopy(net)
            if change=='foreign_member':bad['Containers']['e'*64]={'IPv4Address':'10.23.45.3/24'}
            elif change=='external_net':bad['Internal']=False
            elif change=='wrong_subnet':bad['IPAM']['Config'][0]['Subnet']='10.23.46.0/24'
            else:bad['Labels']['io.tripplanner.synthetic-run']='other'
            with self.subTest(change=change),patch.object(fixture,"run",return_value=SimpleNamespace(stdout=json.dumps([bad]).encode())):
                with self.assertRaises(RuntimeError):fixture.owned_internal_address(container,*args)

    def test_borrowed_image_is_never_built_or_removed_by_fixture_code(self):
        # Actual full product build remains a prior Compose step. This helper
        # owns only synthetic data resources and verifies the borrowed tag.
        source=Path(fixture.__file__).read_text(encoding='utf-8')
        self.assertNotIn('"docker","build"',source)
        self.assertNotIn('"docker","rmi"',source)
        self.assertNotIn('"docker","image","rm"',source)
        self.assertIn('summary["borrowed_standard_image"]=True',source)
        self.assertIn('borrowed.get("RootFS",{}).get("Layers")==obj["RootFS"]["Layers"]',source)
        self.assertIn('"--pull=never"',source)
        self.assertIn('ownership.preflight(standard,(resources,))',source)
        self.assertIn('ownership.cleanup_one(standard,resources,image_id)',source)

    def test_failed_successful_listing_is_never_absence_or_cleanup_success(self):
        item=ownership.Resources("100-1","own-fixture","own-fixture-data","own-fixture-net","100-1","agent-db-storage-100-1")
        fail=subprocess.CalledProcessError(1,["docker","container","ls"],output=b"synthetic daemon failure")
        standard=SimpleNamespace(run=unittest.mock.Mock(side_effect=fail))
        with self.assertRaises(subprocess.CalledProcessError):ownership.preflight(standard,(item,))
        # Failure before attempting creation cannot permit any removal.
        standard.run.reset_mock(); result,errors=ownership.cleanup_one(standard,item,"sha256:"+"d"*64)
        self.assertTrue(all(result.values())); self.assertEqual(errors,0);standard.run.assert_not_called()
        # Once creation was attempted, uncertain readback is a failure, never
        # a reason to delete blindly or assert the resource has gone.
        item.container_attempted=True
        result,errors=ownership.cleanup_one(standard,item,"sha256:"+"d"*64)
        self.assertFalse(result["container"]);self.assertTrue(result["volume"] and result["network"])
        self.assertEqual(standard.run.call_count,1)
        self.assertNotIn("rm",standard.run.call_args.args[0])

    def test_changed_mount_or_label_prevents_any_cleanup_removal(self):
        item=ownership.Resources("100-1","own-fixture","own-fixture-data","own-fixture-net","100-1","agent-db-storage-100-1")
        item.container_attempted=True; item.container_id="c"*64; item.network_id="b"*64;image="sha256:"+"d"*64
        container,_,_=self.private_inspection()
        container["Config"]["Labels"]=dict(item.labels)
        container["Mounts"]=[{"Type":"volume","Name":item.volume,"Destination":"/var/lib/postgresql/data","RW":True}]
        self.assertTrue(ownership.own_container(container,item,image))
        for changed in ("foreign_volume","foreign_label","compose_project","replacement_id","foreign_network"):
            observed=copy.deepcopy(container)
            if changed=="foreign_volume":observed["Mounts"][0]["Name"]="foreign-data"
            elif changed=="foreign_label":observed["Config"]["Labels"]["org.tripplanner.fixture"]="other"
            elif changed=="compose_project":observed["Config"]["Labels"]["com.docker.compose.project"]="other"
            elif changed=="replacement_id":observed["Id"]="f"*64
            else:observed["NetworkSettings"]["Networks"][item.network]["NetworkID"]="f"*64
            calls=[]
            def command(args,**kwargs):
                calls.append(args)
                if args[:3]==["docker","container","ls"]:return SimpleNamespace(stdout=(item.name+"\nforeign-name\n").encode(),returncode=0)
                if args[:3]==["docker","container","inspect"]:return SimpleNamespace(stdout=json.dumps([observed]).encode(),returncode=0)
                self.fail("Changed resource must not be removed")
            with self.subTest(changed=changed):
                result,_=ownership.cleanup_one(SimpleNamespace(run=command),item,image)
                self.assertFalse(result["container"])
                self.assertEqual(len(calls),2)
                self.assertFalse(any("rm" in args for args in calls))

    def test_fixture_rejects_any_skip_or_failed_actual_contract(self):
        source=Path(fixture.__file__).read_text(encoding='utf-8')
        self.assertIn('counts["exit"] or counts["passed"]!=expected_pass or counts["skipped"] or counts["failed_tests"]',source)
        self.assertIn('summary["real_pg_tests_passed"]=9',source)
        self.assertIn('tests/storage/test_postgres_rag_runtime.py',source)
        self.assertEqual(fixture.provision_error_type(b'Agent provisioning failed: ValueError\n'),'ValueError')
        self.assertEqual(fixture.provision_error_type(b'unknown fixture diagnostic'),'unclassified')


if __name__=='__main__':unittest.main()
