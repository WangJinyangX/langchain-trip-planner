"""Pure metadata tests, no Docker subprocess, sockets, database or credentials."""
import ast
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations"))
import agent_pg_management_fixture as fixture


class ManagementContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.resource = SimpleNamespace(nonce="a"*12, name="trip-agent-backup-src-"+"a"*12,
            container_id="b"*64, network="own-net", network_id="c"*64, volume="own-data",
            labels={"org.tripplanner.fixture":"owned","io.tripplanner.synthetic-run":"owned-run"})
        self.path = self.root / (self.resource.nonce + "-manager.json")
        self.path.write_text(json.dumps({"mode":"source","dataset":"synthetic-trip-agent-management:"+"a"*12,
            "target":self.resource.name,"owner":"k"*64,"runtime":"m"*64,"migration":"n"*64}))
        self.manager = fixture.manager_for(self.resource,"sha256:"+"d"*64,self.path,"source",
                                          "synthetic-trip-agent-management:"+"a"*12,self.root)
        self.obj = {
            "Id":"e"*64,"Name":"/"+self.manager.name,"Image":self.manager.image,
            "Config":{"Labels":self.manager.labels,"User":"appuser","WorkingDir":"/app",
                      "Entrypoint":["python"],"Cmd":self.manager.command()},
            "HostConfig":{"NetworkMode":"container:"+self.resource.container_id,"PortBindings":{},
                "Privileged":False,"ReadonlyRootfs":True,"CapDrop":["ALL"],"CapAdd":[],
                "SecurityOpt":["no-new-privileges=true"],"Memory":fixture.MEMORY,
                "NanoCpus":fixture.CPUS,"PidsLimit":fixture.PIDS,"Tmpfs":{fixture.OUTPUT:fixture.TMPFS}},
            "NetworkSettings":{"Networks":{},"Ports":{}},
            "Mounts":[{"Type":"bind","Source":str(self.path),"Destination":fixture.INPUT,"RW":False}],
        }

    def test_fixed_create_command_and_manager_code(self):
        args = fixture.manager_args(self.manager)
        self.assertEqual(args[:3],["docker","container","create"])
        self.assertIn("container:"+self.resource.container_id,args)
        self.assertIn("--pull=never",args)
        self.assertIn("--read-only",args)
        self.assertIn("--cap-drop", args)
        self.assertIn("ALL",args)
        self.assertIn("appuser",args)
        self.assertNotIn("--privileged",args)
        self.assertNotIn("-p",args)
        self.assertNotIn("--publish",args)
        self.assertNotIn("/var/run/docker.sock"," ".join(args))
        self.assertEqual(args[-6:],self.manager.command())
        ast.parse(fixture.MANAGER_CODE)

    def test_valid_metadata_and_possible_tmpfs_mount(self):
        self.assertTrue(fixture.own_manager(self.obj,self.manager))
        other=deepcopy(self.obj)
        other["Mounts"].append({"Type":"tmpfs","Destination":fixture.OUTPUT})
        self.assertTrue(fixture.own_manager(other,self.manager))

    def test_exact_target_name_and_private_input(self):
        other=deepcopy(self.resource)
        other.name="daily"
        with self.assertRaises(RuntimeError):
            fixture.manager_for(other,self.manager.image,self.path,"source",self.manager.dataset,self.root)
        other=deepcopy(self.resource)
        other.container_id="short"
        with self.assertRaises(RuntimeError):
            fixture.manager_for(other,self.manager.image,self.path,"source",self.manager.dataset,self.root)
        other_path=self.root/"other.json"
        other_path.write_text("{}")
        with self.assertRaises(RuntimeError):
            fixture.manager_for(self.resource,self.manager.image,other_path,"source",self.manager.dataset,self.root)

    def test_wrong_id_labels_image_commands(self):
        for key,value in (("Id","short"),("Name","/daily"),("Image","sha256:"+"f"*64)):
            with self.subTest(key=key):
                obj=deepcopy(self.obj);obj[key]=value
                self.assertFalse(fixture.own_manager(obj,self.manager))
        for key,value in (("Labels",{}),("Cmd",["arbitrary"]),("User","root"),("Entrypoint",["sh"])):
            with self.subTest(key=key):
                obj=deepcopy(self.obj);obj["Config"][key]=value
                self.assertFalse(fixture.own_manager(obj,self.manager))
        self.manager.container_id="f"*64
        self.assertFalse(fixture.own_manager(self.obj,self.manager))

    def test_nonroot_readonly_resources_and_no_privileged(self):
        changes={"NetworkMode":"host","PortBindings":{"5432/tcp":[{}]},"Privileged":True,
                 "ReadonlyRootfs":False,"CapDrop":[],"CapAdd":["SYS_ADMIN"],"SecurityOpt":[],
                 "Memory":0,"NanoCpus":0,"PidsLimit":0,"PidMode":"host","IpcMode":"host",
                 "Devices":[{}],"DeviceRequests":[{}],"VolumesFrom":["daily"],"Binds":["/run/socket:/run/socket"],
                 "Tmpfs":{}}
        for key,value in changes.items():
            with self.subTest(key=key):
                obj=deepcopy(self.obj);obj["HostConfig"][key]=value
                self.assertFalse(fixture.own_manager(obj,self.manager))

    def test_mounts_ports_and_other_networks_rejected(self):
        for key,value in (("Source","/other"),("RW",True),("Destination","/wrong")):
            with self.subTest(key=key):
                obj=deepcopy(self.obj);obj["Mounts"][0][key]=value
                self.assertFalse(fixture.own_manager(obj,self.manager))
        obj=deepcopy(self.obj);obj["Mounts"].append({"Type":"volume","Name":"daily"})
        self.assertFalse(fixture.own_manager(obj,self.manager))
        for key,value in (("Networks",{"foreign":{}}),("Ports",{"5432/tcp":[{}]})):
            obj=deepcopy(self.obj);obj["NetworkSettings"][key]=value
            self.assertFalse(fixture.own_manager(obj,self.manager))

    def test_cleanup_never_removes_preexisting_unattempted(self):
        standard=Mock();backup=Mock()
        self.assertTrue(fixture.cleanup_manager(standard,backup,self.manager))
        standard.run.assert_not_called()
        backup.resource_exists.assert_not_called()

    def test_cleanup_wrong_owner_preserves_container(self):
        self.manager.attempted=True
        standard=Mock();backup=Mock()
        backup.resource_exists.return_value=True
        backup.run_json.return_value={**self.obj,"Image":"foreign"}
        self.assertFalse(fixture.cleanup_manager(standard,backup,self.manager))
        standard.run.assert_not_called()

    def test_cleanup_exact_id_and_successful_absence(self):
        self.manager.attempted=True
        standard=Mock();backup=Mock()
        backup.resource_exists.side_effect=[True,False]
        backup.run_json.return_value=self.obj
        standard.run.return_value=SimpleNamespace(returncode=0)
        self.assertTrue(fixture.cleanup_manager(standard,backup,self.manager))
        standard.run.assert_called_once_with(["docker","container","rm","-f",self.obj["Id"]],
                                             timeout=60,check=False)

    def test_cleanup_listing_error_not_absence(self):
        self.manager.attempted=True
        standard=Mock();backup=Mock()
        backup.resource_exists.side_effect=RuntimeError()
        self.assertFalse(fixture.cleanup_manager(standard,backup,self.manager))
        standard.run.assert_not_called()

    def test_foreign_namespace_network_volume_references(self):
        standard=Mock();backup=Mock()
        other="f"*64
        standard.run.return_value=SimpleNamespace(stdout=(self.resource.container_id+"\n"+other+"\n").encode())
        obj={"Id":other,"HostConfig":{"NetworkMode":"bridge"},"NetworkSettings":{"Networks":{}},"Mounts":[]}
        backup.run_json.return_value=obj
        self.assertTrue(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))
        for mode in ("container:"+self.resource.container_id,"container:"+self.resource.name,
                     "container:"+self.resource.container_id[:12]):
            changed=deepcopy(obj);changed["HostConfig"]["NetworkMode"]=mode
            backup.run_json.return_value=changed
            self.assertFalse(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))
        changed=deepcopy(obj);changed["NetworkSettings"]["Networks"]={"other":{"NetworkID":self.resource.network_id}}
        backup.run_json.return_value=changed
        self.assertFalse(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))
        changed=deepcopy(obj);changed["Mounts"]=[{"Type":"volume","Name":self.resource.volume}]
        backup.run_json.return_value=changed
        self.assertFalse(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))

    def test_foreign_list_or_inspect_failure_closed(self):
        standard=Mock();backup=Mock()
        standard.run.side_effect=RuntimeError()
        self.assertFalse(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))
        standard.run.side_effect=None
        standard.run.return_value=SimpleNamespace(stdout=b"short\n")
        self.assertFalse(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))
        standard.run.return_value=SimpleNamespace(stdout=("f"*64+"\n").encode())
        backup.run_json.side_effect=RuntimeError()
        self.assertFalse(fixture.confirm_no_foreign_pg_references(standard,backup,self.resource))

    def test_input_field_scope_and_distinct_generated_values(self):
        data=json.loads(self.path.read_bytes())
        for changed in ({**data,"host":"other"},{**data,"runtime":data["owner"]},
                        {**data,"target":"daily"},{**data,"owner":"not-a-synthetic-token"}):
            self.path.write_text(json.dumps(changed))
            with self.assertRaises(RuntimeError):
                fixture.manager_for(self.resource,self.manager.image,self.path,"source",self.manager.dataset,self.root)

    def test_create_inspect_then_start_verify_and_remove(self):
        standard=Mock();backup=Mock()
        backup.resource_exists.side_effect=[False,True,True,False]
        exited=deepcopy(self.obj);exited["State"]={"Running":False,"ExitCode":0}
        backup.run_json.side_effect=[self.obj,exited,exited]
        reply={"mode":"source","nonroot":True,"pure_libpq":True,"result":{"synthetic":True}}
        standard.run.side_effect=[
            SimpleNamespace(returncode=0,stdout=(self.obj["Id"]+"\n").encode()),
            SimpleNamespace(returncode=0,stdout=json.dumps(reply).encode()),
            SimpleNamespace(returncode=0),
        ]
        with patch.object(fixture,"observe_pg") as check:
            self.assertEqual(fixture.run_manager(standard,backup,self.manager,self.resource,"pg"),
                             {"synthetic":True})
        self.assertEqual(check.call_count,3)
        commands=[call.args[0] for call in standard.run.call_args_list]
        self.assertEqual(commands[0][:3],["docker","container","create"])
        self.assertEqual(commands[1],["docker","container","start","-a",self.obj["Id"]])
        self.assertEqual(commands[2],["docker","container","rm","-f",self.obj["Id"]])

    def test_wrong_postcreate_ownership_never_starts(self):
        standard=Mock();backup=Mock()
        backup.resource_exists.side_effect=[False,True]
        backup.run_json.return_value={**self.obj,"Image":"foreign"}
        standard.run.return_value=SimpleNamespace(returncode=0,stdout=self.obj["Id"].encode())
        with patch.object(fixture,"observe_pg"):
            with self.assertRaises(RuntimeError):
                fixture.run_manager(standard,backup,self.manager,self.resource,"pg")
        self.assertEqual(standard.run.call_count,1)
        self.assertEqual(standard.run.call_args.args[0][:3],["docker","container","create"])
        self.assertTrue(self.manager.attempted)


    def test_dump_capture_exact_cap_without_disk_spill(self):
        child=Mock()
        child.stdout.fileno.return_value=7
        child.wait.return_value=0
        selector=Mock()
        selector.select.return_value=[("read",fixture.selectors.EVENT_READ)]
        context=Mock()
        context.__enter__=Mock(return_value=selector)
        context.__exit__=Mock(return_value=False)
        with patch.object(fixture,"MAX_DUMP_BYTES",8), patch.object(fixture.selectors,"DefaultSelector",return_value=context), \
             patch.object(fixture.os,"read",side_effect=[b"1234",b"5678",b""]) as read:
            self.assertEqual(fixture.bounded_dump_stdout(child),bytearray(b"12345678"))
        self.assertEqual([call.args for call in read.call_args_list],[(7,9),(7,5),(7,1)])
        child.kill.assert_not_called()
        child.stdout.close.assert_called_once()
        self.assertFalse((self.root/"agent-database.dump").exists())

    def test_dump_overlimit_stops_only_child_without_output(self):
        child=Mock();child.stdout.fileno.return_value=7;child.poll.return_value=None
        selector=Mock();selector.select.return_value=[("read",fixture.selectors.EVENT_READ)]
        context=Mock();context.__enter__=Mock(return_value=selector);context.__exit__=Mock(return_value=False)
        with patch.object(fixture,"MAX_DUMP_BYTES",8), patch.object(fixture.selectors,"DefaultSelector",return_value=context), \
             patch.object(fixture.os,"read",side_effect=[b"12345678",b"x"]) as read:
            with self.assertRaises(RuntimeError):
                fixture.bounded_dump_stdout(child)
        self.assertEqual([call.args for call in read.call_args_list],[(7,9),(7,1)])
        child.kill.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=5)
        child.stdout.close.assert_called_once()
        self.assertFalse((self.root/"agent-database.dump").exists())

    def test_dump_timeout_or_read_failure_stops_own_child(self):
        for scenario in ("timeout","read_error","wait_timeout"):
            with self.subTest(scenario=scenario):
                child=Mock();child.stdout.fileno.return_value=7;child.poll.return_value=None
                selector=Mock()
                selector.select.return_value=[] if scenario=="timeout" else [("read",fixture.selectors.EVENT_READ)]
                context=Mock();context.__enter__=Mock(return_value=selector);context.__exit__=Mock(return_value=False)
                if scenario=="wait_timeout":
                    child.wait.side_effect=[fixture.subprocess.TimeoutExpired("fixed",1),0]
                with patch.object(fixture.selectors,"DefaultSelector",return_value=context), \
                     patch.object(fixture.os,"read",side_effect=OSError() if scenario=="read_error" else [b"ok",b""]):
                    with self.assertRaises((RuntimeError,OSError,fixture.subprocess.TimeoutExpired)):
                        fixture.bounded_dump_stdout(child)
                child.kill.assert_called_once_with()
                self.assertEqual(child.wait.call_args.kwargs,{"timeout":5})
                child.stdout.close.assert_called_once()

    def test_dump_empty_nonzero_or_unconfirmed_cleanup_reject(self):
        for chunks,status,kill_error in (([b""],0,False),([b"some",b""],1,False),([b""],0,True)):
            child=Mock();child.stdout.fileno.return_value=7;child.poll.return_value=None if kill_error else status
            child.wait.return_value=status
            if kill_error:
                child.kill.side_effect=OSError()
            selector=Mock();selector.select.return_value=[("read",fixture.selectors.EVENT_READ)]
            context=Mock();context.__enter__=Mock(return_value=selector);context.__exit__=Mock(return_value=False)
            with patch.object(fixture.selectors,"DefaultSelector",return_value=context), \
                 patch.object(fixture.os,"read",side_effect=chunks):
                with self.assertRaises((RuntimeError,OSError)):
                    fixture.bounded_dump_stdout(child)
            child.stdout.close.assert_called_once()

    def test_capture_fixed_immutable_source_command_no_other_process(self):
        with patch.object(fixture.subprocess,"Popen") as popen, patch.object(fixture,"bounded_dump_stdout") as capture:
            capture.return_value=bytearray(b"fixture")
            self.assertEqual(fixture.capture_synthetic_dump(self.resource.container_id),bytearray(b"fixture"))
            popen.assert_called_once_with(["docker","exec",self.resource.container_id,"pg_dump","-U","trip",
                 "-d","trip_agent","-Fc","--no-owner","--no-acl"],stdin=fixture.subprocess.DEVNULL,
                 stdout=fixture.subprocess.PIPE,stderr=fixture.subprocess.DEVNULL)
            capture.assert_called_once_with(popen.return_value)
        with patch.object(fixture.subprocess,"Popen") as popen:
            with self.assertRaises(RuntimeError):
                fixture.capture_synthetic_dump("daily")
            popen.assert_not_called()

    def test_private_file_only_after_size_and_exclusivity_check(self):
        path=self.root/"agent-database.dump"
        with self.assertRaises(RuntimeError):
            fixture.exclusive_private_bytes(path,b"too-large",1)
        self.assertFalse(path.exists())
        with self.assertRaises(RuntimeError):
            fixture.exclusive_private_bytes(path,b"",8)
        self.assertFalse(path.exists())
        # Windows pure test does not assert POSIX permissions; actual hosted
        # Linux path invokes os.fchmod before the first byte is written.
        with patch.object(fixture.os,"fchmod",create=True) as mode:
            fixture.exclusive_private_bytes(path,b"fixture",8)
            mode.assert_called_once()
            self.assertEqual(mode.call_args.args[1],0o600)
            with self.assertRaises(FileExistsError):
                fixture.exclusive_private_bytes(path,b"new",8)
        self.assertEqual(path.read_bytes(),b"fixture")


    def test_restore_all_13_exact_and_role_contract_separate(self):
        a={"fingerprints":{str(i):{"rows":i,"sha256":"fixed"} for i in range(13)},
           "binary_copy_exact":True,"marker":{"enrollment_state":"fresh_ready"}}
        report={"all_binary_table_fingerprints_verified":True,"table_count":13,"rows_verified":sum(range(13))}
        self.assertTrue(fixture.restore_contract(a,deepcopy(a),report))
        b=deepcopy(a);b["fingerprints"]["1"]["sha256"]="changed"
        self.assertFalse(fixture.restore_contract(a,b,report))
        b=deepcopy(a);b["fingerprints"].pop("1")
        self.assertFalse(fixture.restore_contract(b,b,report))
        self.assertFalse(fixture.restore_contract(a,a,{**report,"rows_verified":0}))


if __name__=="__main__":
    unittest.main()
