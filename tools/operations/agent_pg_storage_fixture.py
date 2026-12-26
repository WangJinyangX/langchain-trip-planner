"""Standard CI: real isolated Agent PG storage tests on the already built role."""
from __future__ import annotations
import ast
import hashlib
import importlib.metadata
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[2]
IMAGE_TAG="trip-planner-postgres:17.12-pgvector1.0.0"
TRACKED_FIXTURE_INPUTS=(".github/workflows/ci.yml","deploy/images/postgres.Dockerfile",
    "backend/app/storage/database.py","backend/app/storage/migrations/001_agent_storage.sql",
    "backend/scripts/provision_agent_database.py","backend/tests/storage/test_postgres_integration.py",
    "backend/tests/storage/test_legacy_import_integration.py","backend/tests/storage/test_ledger_migration_integration.py",
    "backend/tests/storage/test_finalize_legacy_integration.py","backend/tests/storage/test_postgres_rag_runtime.py",
    "tools/operations/agent_pg_storage_fixture.py","tools/operations/agent_pg_test_observer.py",
    "tools/operations/agent_pg_backup_fixture.py")


def run(args,*,cwd=ROOT,env=None,check=True,timeout=None):
    return subprocess.run(args,cwd=cwd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          check=check,timeout=timeout)


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()


def guard():
    if os.getenv("GITHUB_REPOSITORY")!="WangJinyangX/langchain-trip-planner" or os.getenv("RUNNER_ENVIRONMENT")!="github-hosted":
        raise RuntimeError("Only ordinary repository hosted CI may provision this fixture")
    event=os.getenv("GITHUB_EVENT_NAME")
    ref=os.getenv("GITHUB_REF","")
    if not ((event=="push" and ref=="refs/heads/main")
            or (event=="pull_request" and os.getenv("GITHUB_BASE_REF")=="main"
                and re.fullmatch(r"refs/pull/[0-9]+/merge",ref))):
        raise RuntimeError("Expected exact standard repository CI trigger")
    revision=run(["git","rev-parse","HEAD"]).stdout.decode().strip()
    if not re.fullmatch(r"[0-9a-f]{40}",revision) or revision!=os.getenv("GITHUB_SHA"):
        raise RuntimeError("Actual CI source revision differs")
    # Generated ignored runtime/test files are not source mutations. All
    # critical helper/test files must themselves be tracked at this exact HEAD.
    tracked=run(["git","ls-files","--error-unmatch","--",*TRACKED_FIXTURE_INPUTS],check=False)
    if tracked.returncode or sorted(tracked.stdout.decode().splitlines()) != sorted(TRACKED_FIXTURE_INPUTS):
        raise RuntimeError("Required exact CI/storage fixture inputs must be tracked")
    if run(["git","diff","--quiet","HEAD","--",*TRACKED_FIXTURE_INPUTS,
            "backend/app/storage","backend/tests/storage","tools/operations"],check=False).returncode:
        raise RuntimeError("Checked out CI/storage/build fixture source differs")
    if (not re.fullmatch(r"[0-9]+",os.getenv("GITHUB_RUN_ID",""))
        or not re.fullmatch(r"[0-9]+",os.getenv("GITHUB_RUN_ATTEMPT",""))):
        raise RuntimeError("Unexpected runner identity")
    return revision

def start_postgres(options, image_id, user, password):
    # Let the Docker client inherit the synthetic password without an env file or argv value.
    return run(["docker", "run", *options, "--env", "POSTGRES_USER=" + user,
                "--env", "POSTGRES_DB=postgres", "--env", "POSTGRES_PASSWORD", image_id],
               env={**os.environ, "POSTGRES_PASSWORD": password}, check=False, timeout=90)


def secret_file(path,value):
    with path.open("x",encoding="utf-8") as output:
        os.fchmod(output.fileno(),0o600)
        output.write(value+"\n")
    return path


def approved_test_failures(output,testfiles):
    allowed=set()
    for item in testfiles:
        file=ROOT/"backend"/item
        tree=ast.parse(file.read_bytes())
        allowed.update((item,node.name) for node in ast.walk(tree)
                       if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name.startswith("test_"))
    seen=set()
    for line in output.decode("utf-8",errors="replace").splitlines():
        match=re.match(r"^(?:FAILED|ERROR) (tests/storage/[A-Za-z0-9_]+\.py)::(?:[A-Za-z0-9_]+::)?(test_[A-Za-z0-9_]+)",line)
        if match and (match.group(1),match.group(2)) in allowed:
            seen.add(match.group(2))
    return sorted(seen)


def provision_error_type(output):
    allowed={"StorageUnavailable","ValueError","KeyError","TypeError","OperationalError","ProgrammingError",
             "UndefinedFunction","UndefinedTable","InvalidParameterValue","InvalidSchemaName",
             "InsufficientPrivilege","DuplicateTable","ForeignKeyViolation","UniqueViolation","CheckViolation",
             "SyntaxError","DataError","IntegrityError","InternalError","InterfaceError","NotSupportedError"}
    observed=set()
    for line in output.decode("utf-8",errors="replace").splitlines():
        match=re.fullmatch(r"Agent provisioning failed: ([A-Za-z][A-Za-z0-9]+)",line)
        if match and match.group(1) in allowed:
            observed.add(match.group(1))
    return next(iter(observed)) if len(observed)==1 else "unclassified"


def actual_counts(result,testfiles):
    text=result.stdout.decode("utf-8",errors="replace")
    passed=re.findall(r"(\d+) passed",text)
    skipped=re.findall(r"(\d+) skipped",text)
    # Approved source-defined test names only; never a raw assertion, path,
    # actual DB contents, compiler output or credentials.
    return {"passed":int(passed[-1]) if passed else 0,
            "skipped":int(skipped[-1]) if skipped else 0,
            "exit":result.returncode,"failed_tests":approved_test_failures(result.stdout,testfiles)}


def owned_internal_address(container, network_id, network_name, run_id, name, image_id):
    """Resolve exactly the one newly created own internal fixture endpoint."""
    if (
        container.get("Id") is None or container.get("Name") != "/"+name or
        container.get("Image") != image_id or
        container.get("Config",{}).get("Labels",{}).get("io.tripplanner.synthetic-run") != run_id or
        container.get("HostConfig",{}).get("NetworkMode") != network_name or
        container.get("HostConfig",{}).get("PortBindings") not in (None,{}) or
        any(value for value in (container.get("NetworkSettings",{}).get("Ports") or {}).values())
    ):
        raise RuntimeError("Fixture container identity or port boundary differs")
    networks=container.get("NetworkSettings",{}).get("Networks",{})
    if set(networks)!={network_name} or networks[network_name].get("NetworkID")!=network_id:
        raise RuntimeError("Fixture network attachment differs")
    obj=json.loads(run(["docker","network","inspect",network_id]).stdout)
    if len(obj)!=1:
        raise RuntimeError("Fixture network inspection differs")
    net=obj[0]
    members=net.get("Containers",{})
    if (net.get("Id")!=network_id or net.get("Name")!=network_name or net.get("Internal") is not True
        or net.get("Labels",{}).get("io.tripplanner.synthetic-run")!=run_id
        or set(members)!={container["Id"]}):
        raise RuntimeError("Fixture must be only own attached internal container")
    address=ipaddress.ip_address(networks[network_name]["IPAddress"])
    cidrs=[ipaddress.ip_network(item["Subnet"]) for item in net["IPAM"]["Config"] if item.get("Subnet")]
    if (address.version!=4 or not address.is_private or address.is_loopback or
        sum(address in subnet for subnet in cidrs)!=1 or
        ipaddress.ip_interface(members[container["Id"]]["IPv4Address"]).ip!=address):
        raise RuntimeError("Exact internal fixture IPv4 identity unavailable")
    return str(address)


class FixtureLoopback:
    """Private host-local test listener, fixed to the one verified own DB.

    Only this owner-hosted synthetic control constructs it from the just-read
    internal Docker endpoint. There is no configurable remote destination,
    public bind, other port, credential-bearing log, or application exposure.
    """
    def __init__(self, verified_internal_address):
        address=ipaddress.ip_address(verified_internal_address)
        if address.version!=4 or not address.is_private or address.is_loopback:
            raise ValueError("Expected internal fixture IPv4 address")
        self.stop_event=threading.Event()
        self.error_count=0
        event=self.stop_event
        outer=self
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    with socket.create_connection((str(address),5432),timeout=3) as db:
                        db.settimeout(65)
                        self.request.settimeout(65)
                        connections=(self.request,db)
                        while not event.is_set():
                            readable,_,_=select.select(connections,[],[],0.5)
                            for src in readable:
                                target=db if src is self.request else self.request
                                payload=src.recv(65536)
                                if not payload:
                                    return
                                target.sendall(payload)
                except (OSError,ValueError):
                    if not event.is_set():
                        outer.error_count+=1
        # Never let socketserver log request data, local addresses or traces.
        class Server(socketserver.ThreadingTCPServer):
            daemon_threads=False
            block_on_close=True
            allow_reuse_address=False
            def handle_error(self,request,client_address):
                outer.error_count+=1
        self.server=Server(("127.0.0.1",0),Handler,bind_and_activate=True)
        if self.server.server_address[0]!="127.0.0.1":
            self.server.server_close()
            raise RuntimeError("Fixture host listener must be loopback")
        self.port=int(self.server.server_address[1])
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={"poll_interval":0.25},daemon=False)
        self.thread.start()
    def close(self):
        self.stop_event.set()
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        return not self.thread.is_alive() and self.server.fileno()==-1


def docker_fixture(folder,head,summary):
    import psycopg
    from psycopg import pq
    from psycopg.conninfo import make_conninfo
    if (psycopg.__version__,importlib.metadata.version("pgvector"),pq.__impl__)!=("3.3.10","0.5.1","python"):
        raise RuntimeError("Pure driver fixture identity differs")
    summary["python_driver"]={"psycopg":"3.3.10","pgvector":"0.5.1","implementation":"python",
                              "libpq_version":pq.version(),"python":sys.version.split()[0]}
    runid=os.environ["GITHUB_RUN_ID"]+"-"+os.environ["GITHUB_RUN_ATTEMPT"]
    if not re.fullmatch(r"[0-9]+-[0-9]+",runid):
        raise ValueError("Unexpected runner identity")
    name="trip-pgfixture-"+runid
    tag=IMAGE_TAG
    network=name+"-net"
    volume=name+"-data"
    # Reuse the separately audited two-server ownership/absence/cleanup
    # contract here too. This fixture owns exactly one independently named DB.
    if __package__:
        from . import agent_pg_backup_fixture as ownership
    else:
        import agent_pg_backup_fixture as ownership
    standard=SimpleNamespace(run=run)
    resources=ownership.Resources(runid,name,volume,network,runid,"agent-db-storage-"+runid)
    image_id=None
    cleanup={"container":True,"network":True,"volume":True,"image":True,"host_loopback":True}
    try:
        summary["stage"]="reuse_actual_ci_build"
        actual=json.loads(run(["docker","image","inspect",tag]).stdout)
        if len(actual)!=1:
            raise RuntimeError("Expected unique already built PostgreSQL role")
        obj=actual[0]
        image_id=obj.get("Id","")
        if (not re.fullmatch(r"sha256:[0-9a-f]{64}",image_id)
            or obj.get("Os")!="linux" or obj.get("Architecture")!="amd64"
            or (obj.get("Config",{}).get("Labels") or {}).get("org.opencontainers.image.revision")!=head
            or not obj.get("RootFS",{}).get("Layers")
            or not all(re.fullmatch(r"sha256:[0-9a-f]{64}",value) for value in obj["RootFS"]["Layers"])):
            raise RuntimeError("Already-built PostgreSQL role/source identity differs")
        summary["borrowed_standard_image"]=True
        summary["actual_ordered_layers_sha256"]=hashlib.sha256(
            json.dumps(obj["RootFS"]["Layers"],separators=(",",":")).encode()).hexdigest()
        summary["image_id"]=image_id
        summary["stage"]="fixture"
        # Successful exact name listing (not an arbitrary inspect failure)
        # establishes absence before any create is attempted.
        ownership.preflight(standard,(resources,))
        labels=ownership.label_args(resources)
        summary["stage"]="fixture_internal_network"
        resources.network_attempted=True
        network_id=run(["docker","network","create","--internal",*labels,network],timeout=30).stdout.decode().strip()
        if not re.fullmatch(r"[0-9a-f]{64}",network_id):
            raise RuntimeError("Unexpected created private fixture network identity")
        resources.network_id=network_id
        network_readback=ownership.run_json(standard,["docker","network","inspect",network_id])
        if not ownership.own_network(network_readback,resources,empty=True):
            raise RuntimeError("Created fixture network ownership differs")
        summary["stage"]="fixture_volume"
        resources.volume_attempted=True
        created_volume=run(["docker","volume","create",*labels,volume],timeout=30).stdout.decode().strip()
        if created_volume!=volume or not ownership.own_volume(
                ownership.run_json(standard,["docker","volume","inspect",volume]),resources):
            raise RuntimeError("Created fixture volume ownership differs")
        admin_password=secrets.token_urlsafe(48)
        summary["stage"]="fixture_container"
        resources.container_attempted=True
        start=start_postgres(["-d","--pull=never","--name",name,"--network",network,*labels,"--memory","768m","--cpus","1.5",
                   "--mount","type=volume,source="+volume+",target=/var/lib/postgresql/data"],
                   image_id, "postgres", admin_password)
        summary["container_run_exit"]=start.returncode
        if ownership.resource_exists(standard,"container",name):
            observed=ownership.run_json(standard,["docker","container","inspect",name])
            if not ownership.own_container(observed,resources,image_id):
                raise RuntimeError("Created fixture container ownership differs")
            resources.container_id=observed["Id"]
        if start.returncode or not resources.container_id or resources.container_id!=start.stdout.decode().strip():
            raise RuntimeError("Expected exact own created container identity")
        summary["stage"]="fixture_internal_identity"
        address=owned_internal_address(observed,resources.network_id,network,runid,name,image_id)
        summary["owned_internal_endpoint_verified"]=True
        if run(["docker","port",resources.container_id,"5432/tcp"],check=False,timeout=10).returncode==0:
            raise RuntimeError("Internal fixture must not publish a Docker host port")
        summary["docker_host_port_published"]=False
        summary["stage"]="fixture_database_ready"
        for _ in range(75):
            if run(["docker","exec",resources.container_id,"pg_isready","-h","127.0.0.1","-U","postgres","-d","postgres"],check=False,timeout=6).returncode==0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Synthetic PostgreSQL did not become ready on TCP")
        observed=ownership.run_json(standard,["docker","container","inspect",resources.container_id])
        if (not ownership.own_container(observed,resources,image_id)
            or owned_internal_address(observed,resources.network_id,network,runid,name,image_id)!=address):
            raise RuntimeError("Exact fixture owner/endpoint changed before private loopback")
        summary["stage"]="fixture_private_loopback"
        resources.relay=FixtureLoopback(address)
        port=resources.relay.port
        admin=secret_file(folder/"admin.dsn",make_conninfo(host="127.0.0.1",port=port,dbname="postgres",
                                                            user="postgres",password=admin_password))
        if any(os.environ.get(key) for key in ("PGSERVICE","PGSERVICEFILE","PGHOSTADDR","PGOPTIONS","PGPASSFILE",
                                               "PGSSLCERT","PGSSLKEY","PGSSLROOTCERT","PGSSLMODE","PGREQUIRESSL",
                                               "PGTARGETSESSIONATTRS","PGCHANNELBINDING","PGGSSENCMODE")):
            raise RuntimeError("Ambient PostgreSQL connection options are forbidden in this control")
        with psycopg.connect(admin.read_text().strip(),connect_timeout=5) as probe:
            result=probe.execute("SELECT current_database(),current_user,current_setting('server_version')").fetchone()
            if result is None or tuple(result[:2])!=("postgres","postgres") or not re.fullmatch(r"17\.12(?:\s.*)?",result[2]):
                raise RuntimeError("Private loopback did not transport the actual fixed own PostgreSQL identity")
        summary["actual_private_loopback_postgres_verified"]=True
        # Four fixture DBs and roles are unique and independently provisioned.
        for mode,nonce,prefix,stage in (("fixture","fresh_"+runid.replace("-","_"),"AGENT_DB_TEST_","fresh"),
                                        ("legacy-fixture","legacy_"+runid.replace("-","_"),"AGENT_DB_IMPORT_TEST_","legacy"),
                                        ("legacy-fixture","final_"+runid.replace("-","_"),"AGENT_DB_FINALIZE_TEST_","finalize"),
                                        ("fixture","rag_"+runid.replace("-","_"),"AGENT_DB_RAG_TEST_","rag")):
            legacy=mode=="legacy-fixture"
            database=("trip_agent_import_test_" if legacy else "trip_agent_test_")+nonce
            dataset=("synthetic-trip-agent-import-test:" if legacy else "synthetic-trip-agent-test:")+nonce
            rt="trip_agent_runtime_test_"+nonce;mg="trip_agent_migrator_test_"+nonce
            runtime=secret_file(folder/(nonce+"-runtime.dsn"),make_conninfo(host="127.0.0.1",port=port,
                      dbname=database,user=rt,password=secrets.token_urlsafe(48)))
            migrator=secret_file(folder/(nonce+"-migrator.dsn"),make_conninfo(host="127.0.0.1",port=port,
                      dbname=database,user=mg,password=secrets.token_urlsafe(48)))
            summary["stage"]=stage+"_provision"
            cmd=[sys.executable,"-B","-m","scripts.provision_agent_database","--mode",mode,
                 "--admin-dsn",str(admin),"--runtime-dsn",str(runtime),"--migration-dsn",str(migrator),
                 "--host","127.0.0.1","--port",str(port),"--admin-role","postgres","--database",database,
                 "--runtime-role",rt,"--migration-role",mg,"--dataset-id",dataset]
            provision=run(cmd,cwd=ROOT/"backend",env=os.environ,check=False,timeout=120)
            (folder/(nonce+"-provision.log")).write_bytes(provision.stdout)
            if provision.returncode:
                summary["failure_kind"]="synthetic_provision"
                summary["provision_error_type"]=provision_error_type(provision.stdout)
                return False
            evidence=json.loads(provision.stdout)
            if (evidence["postgres"]!="17.12" or evidence["pgvector"]!="1.0.0" or not evidence["created_new_database"] or
                evidence["enrollment_state"]!=("legacy_pending" if legacy else "fresh_ready")):
                raise RuntimeError("Actual provisioning evidence differs")
            summary[stage+"_schema_sha256"]=evidence["schema_sha256"]
            if stage=="fresh":
                # A read-only, exact runtime identity/type registration
                # observation localizes setup before the actual test suite.
                summary["stage"]="fresh_runtime_readonly_observation"
                step="connect"
                try:
                    from psycopg.rows import dict_row
                    from pgvector.psycopg import register_vector
                    with psycopg.connect(runtime.read_text().strip(),row_factory=dict_row,connect_timeout=5) as probe:
                        summary["runtime_login"]=True
                        step="readonly_transaction_contract"
                        probe.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                        probe.execute("SELECT set_config('statement_timeout',%s,true)",("5000",))
                        probe.execute("SET LOCAL search_path TO pg_catalog,agent_storage,public")
                        step="current_pg_identity"
                        identity=probe.execute("""SELECT current_database() AS db,current_user AS role,
                            current_setting('server_version_num')::int AS version,
                            (SELECT extversion FROM pg_extension WHERE extname='vector') AS vector""").fetchone()
                        if identity!={"db":database,"role":rt,"version":170012,"vector":"1.0.0"}:
                            raise RuntimeError("Actual runtime identity differs")
                        summary["runtime_database_role_version"]=True
                        step="actual_marker_and_schema"
                        marker=probe.execute("SELECT dataset_id,enrollment_state FROM agent_storage.dataset WHERE singleton").fetchone()
                        migration=probe.execute("SELECT source_sha256 FROM agent_storage.schema_migration WHERE version=1").fetchone()
                        if marker!={"dataset_id":dataset,"enrollment_state":"fresh_ready"} or migration!={"source_sha256":evidence["schema_sha256"]}:
                            raise RuntimeError("Actual runtime marker or schema source differs")
                        summary["runtime_marker_and_schema"]=True
                        step="actual_driver_vector_registration"
                        register_vector(probe)
                        summary["runtime_vector_registration"]=True
                except Exception as err:
                    from agent_pg_test_observer import classify_exception
                    summary["runtime_observation_step"]=step
                    summary["runtime_observation_failure"]=classify_exception(err)
                    # Do not hide failure of the actual role/read-only contract.
                    return False
            env=dict(os.environ)
            values={"DISPOSABLE":"1","HOST":"127.0.0.1","PORT":str(port),"NAME":database,
                    "DATASET_ID":dataset,"PGVECTOR_VERSION":"1.0.0"}
            if legacy:
                values.update(MIGRATOR_ROLE=mg,RUNTIME_ROLE=rt,MIGRATOR_DSN_FILE=str(migrator),RUNTIME_DSN_FILE=str(runtime))
                if stage=="finalize":
                    owner=secret_file(folder/(nonce+"-owner.dsn"),make_conninfo(host="127.0.0.1",port=port,
                                    dbname=database,user="postgres",password=admin_password))
                    values.update(OWNER_ROLE="postgres",OWNER_DSN_FILE=str(owner))
                    testfiles=["tests/storage/test_finalize_legacy_integration.py"]
                else:
                    testfiles=["tests/storage/test_legacy_import_integration.py","tests/storage/test_ledger_migration_integration.py"]
                expected_pass=4
            else:
                values.update(ROLE=rt,DSN_FILE=str(runtime))
                testfiles=["tests/storage/test_postgres_integration.py"]
                expected_pass=6
                if stage=="rag":
                    testfiles=["tests/storage/test_postgres_rag_runtime.py"]
                    expected_pass=2
            prefixes=("AGENT_DB_TEST_","AGENT_DB_IMPORT_TEST_","AGENT_DB_FINALIZE_TEST_","AGENT_DB_RAG_TEST_","AGENT_DB_BACKUP_TEST_")
            for key in list(env):
                if key.startswith(prefixes):
                    env.pop(key)
            env.update({prefix+k:v for k,v in values.items()})
            summary["stage"]=stage+"_actual_tests"
            observer=folder/(nonce+"-observer.json")
            env["TRIP_PG_TEST_OBSERVER_RECEIPT"]=str(observer)
            env["PYTHONPATH"]=str(ROOT/"tools/operations")
            test=run([sys.executable,"-B","-m","pytest","-q","-p","no:cacheprovider","-p","agent_pg_test_observer",
                      "--confcutdir","tests/storage","--basetemp",str(folder/(nonce+"-pytest")),*testfiles],
                     cwd=ROOT/"backend",env=env,check=False,timeout=300)
            (folder/(nonce+"-tests.log")).write_bytes(test.stdout)
            counts=actual_counts(test,testfiles)
            summary[stage+"_test_counts"]=counts
            if not observer.is_file():
                summary["failure_kind"]="fixed_test_observer_missing"
                return False
            from agent_pg_test_observer import ALLOWED_TYPES
            events=json.loads(observer.read_bytes())
            if (not isinstance(events,list) or len(events)>30
                or any(not isinstance(event,dict) or set(event)!={"test","stage","type","sqlstate"} or
                       event["test"] not in counts["failed_tests"] or event["stage"] not in ("setup","call","teardown")
                       or event["type"] not in ALLOWED_TYPES|{"unclassified"}
                       or (event["sqlstate"] is not None and (not isinstance(event["sqlstate"],str)
                           or re.fullmatch(r"[A-Z0-9]{5}",event["sqlstate"]) is None))
                       for event in events)
                or set(counts["failed_tests"])!={event["test"] for event in events}):
                raise RuntimeError("Fixed pytest observation boundary differs")
            summary[stage+"_failure_events"]=events
            if counts["exit"] or counts["passed"]!=expected_pass or counts["skipped"] or counts["failed_tests"]:
                summary["failure_kind"]="actual_integration"
                return False
        summary["stage"]="passed_actual_fixture"
        summary["real_pg_tests_passed"]=9
        return True
    finally:
        # Same independently reviewed per-resource cleanup implementation as
        # the two-server backup fixture: creation-attempt flag, exact ownership
        # revalidation before each removal, real successful absence listing.
        # A daemon error, unrelated identity, foreign member or mount stops
        # cleanup of that resource and never counts as successful absence.
        own_results,errors=ownership.cleanup_one(standard,resources,image_id)
        cleanup.update({"container":own_results["container"],"volume":own_results["volume"],
                        "network":own_results["network"],"host_loopback":own_results["loopback"]})
        summary["host_loopback_connection_errors"]=errors
        if image_id:
            # The pre-existing actual Compose image was borrowed, never
            # removed. Verify the actual tag, config ID and ordered layers.
            try:
                borrowed=ownership.run_json(standard,["docker","image","inspect",tag])
                cleanup["image"]=(borrowed.get("Id")==image_id
                                  and borrowed.get("RootFS",{}).get("Layers")==obj["RootFS"]["Layers"])
            except Exception:
                cleanup["image"]=False
        summary["cleanup"]=cleanup


def main():
    summary={"format":1,"purpose":"standard_ci_real_synthetic_pg_storage_only",
             "promotionAllowed":False,"publication":False,"real_pg_tests_passed":0,"stage":"guard"}
    success=False
    try:
        head=guard()
        summary["sourceRevision"]=head
        with tempfile.TemporaryDirectory(prefix="trip-ci-pg-fixture-",dir=os.environ["RUNNER_TEMP"]) as work:
            folder=Path(work)
            success=docker_fixture(folder,head,summary)
    except Exception as exc:
        summary["errorType"]=type(exc).__name__
    if not all(summary.get("cleanup",{}).values()):
        success=False
        summary["failure_kind"]="cleanup"
    elif success and summary.get("host_loopback_connection_errors")!=0:
        success=False
        summary["failure_kind"]="private_loopback_transport"
    summary["outcome"]="passed" if success else "failed"
    print(json.dumps(summary,sort_keys=True),flush=True)
    return 0 if success else 1


if __name__=="__main__":
    raise SystemExit(main())
