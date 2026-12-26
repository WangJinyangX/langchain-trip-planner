"""Hosted-only, two independently owned synthetic Agent PostgreSQL fixtures.

This control exercises the original fresh provisioning, pg_dump, restore_data
and restore_roles functions without a host listener. It is not the legacy
migration, joint Java/Agent recovery, actual daily recovery, or publication.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import subprocess
import sys
import tempfile
import textwrap
import time

ROOT = Path(__file__).resolve().parents[2]
PG_TAG = "trip-planner-postgres:17.12-pgvector1.0.0"
AGENT_TAG = "langchain-trip-planner-agent:latest"
INPUT = "/app/fixture-input.json"
OUTPUT = "/app/runtime"
MEMORY = 256 * 1024 * 1024
PIDS = 64
CPUS = 500_000_000
MAX_DUMP_BYTES = 16 * 1024 * 1024
DUMP_TIMEOUT_SECONDS = 120
MAX_SUMMARY_BYTES = 1024 * 1024
TMPFS = "rw,noexec,nosuid,nodev,size=16m,mode=1777"
CID = re.compile(r"[a-f0-9]{64}\Z")
DATASET = re.compile(r"synthetic-trip-agent-management:[a-f0-9]{12}\Z")

# Executed only inside the exact independently owned PG network namespace.
# The only destinations are fixed loopback and the owned clone hostname for
# private credentials output; no external requests or arbitrary SQL/commands.
MANAGER_CODE = "try:\n" + textwrap.indent(r"""
import json, os, sys
from pathlib import Path
from types import SimpleNamespace
import importlib.metadata
import psycopg
from psycopg import pq
from psycopg.conninfo import make_conninfo
from app.storage.database import DatabaseSettings, PostgresDatabase, reject_ambient_connection_options
from app.storage.ledger import PostgresBudgetLedger
from scripts.provision_agent_database import provision
sys.path.insert(0, "/app/scripts")
from scripts.backup_agent_database import restore_roles, _write_secret
def require(ok):
    if not ok:
        raise RuntimeError("Synthetic manager contract differs")
reject_ambient_connection_options()
require(os.getuid() != 0 and pq.__impl__ == "python" and pq.version() == 170012
        and psycopg.__version__ == "3.3.10" and importlib.metadata.version("pgvector") == "0.5.1")
input_path = Path("/app/fixture-input.json")
out = Path("/app/runtime")
data = json.loads(input_path.read_bytes())
mode, dataset, target = sys.argv[1:]
require(data["mode"] == mode and data["dataset"] == dataset and data["target"] == target)
if mode == "source":
    require(set(data) == {"mode", "dataset", "target", "owner", "runtime", "migration"})
    paths = {kind: out / (kind + ".dsn") for kind in ("owner", "runtime", "migration")}
    for kind, path in paths.items():
        _write_secret(path, make_conninfo(host="127.0.0.1", port=5432,
            dbname="postgres" if kind == "owner" else "trip_agent",
            user={"owner":"trip","runtime":"trip_agent_runtime","migration":"trip_agent_migrator"}[kind],
            password=data[kind]))
    identity = out / "embedding.json"
    identity.write_text(json.dumps({"provider":"compatible","endpoint":"https://fixture.invalid/v1",
        "model":"synthetic-3072","dimensions":3072}), encoding="utf-8")
    result = provision(SimpleNamespace(mode="fresh", host="127.0.0.1", port=5432,
        admin_role="trip", database="trip_agent", runtime_role="trip_agent_runtime",
        migration_role="trip_agent_migrator", dataset_id=dataset, embedding_identity=identity,
        admin_dsn=paths["owner"], runtime_dsn=paths["runtime"], migration_dsn=paths["migration"]))
    # Local synthetic reserve only. Never send a model or provider request.
    db = PostgresDatabase(DatabaseSettings(paths["runtime"], dataset, "127.0.0.1", 5432,
         "trip_agent", "trip_agent_runtime", purpose="runtime"))
    ledger = PostgresBudgetLedger(db, "synthetic-management", {"text":2,"vision":2,"embedding":2,"amap":2})
    require(ledger.create() and ledger.reserve("text") == 1)
    require(ledger.counts() == {"text":1,"vision":0,"embedding":0,"amap":0})
elif mode == "target":
    require(set(data) == {"mode", "dataset", "target", "owner"})
    result = restore_roles(out, 5432, "trip", data["owner"], target, dataset)
else:
    raise RuntimeError("Unexpected synthetic manager mode")
print(json.dumps({"mode":mode,"nonroot":True,"pure_libpq":True,"result":result}, sort_keys=True))
""".strip() + "\n", "    ") + 'except Exception:\n    print("Synthetic manager failed")\n    raise SystemExit(1)\n'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def exact_id(value):
    return isinstance(value, str) and CID.fullmatch(value) is not None


@dataclass
class Manager:
    name: str
    pg_id: str
    pg_name: str
    labels: dict
    image: str
    input_file: Path
    input_sha256: str
    mode: str
    dataset: str
    attempted: bool = False
    container_id: str | None = None

    def command(self):
        return ["-B", "-c", MANAGER_CODE, self.mode, self.dataset, self.pg_name]


def manager_for(resource, agent_id, path, mode, dataset, private_root):
    require(mode in {"source", "target"} and DATASET.fullmatch(dataset) is not None,
            "Expected fixed synthetic management dataset and mode")
    require(exact_id(resource.container_id) and re.fullmatch(r"sha256:[a-f0-9]{64}", agent_id),
            "Expected actual immutable PG and Agent IDs")
    require(private_root.is_absolute() and private_root.resolve() == private_root and private_root.is_dir()
            and path == private_root / (resource.nonce + "-manager.json")
            and path.is_absolute() and path.resolve() == path and path.is_file() and not path.is_symlink()
            and "," not in str(path) and path.stat().st_size <= 4096, "Expected exact private synthetic input")
    require((mode == "source" and resource.name == "trip-agent-backup-src-" + resource.nonce)
            or (mode == "target" and resource.name == "trip-final-restore-pg-" + resource.nonce),
            "Manager target must be the exact own synthetic fixture")
    raw = path.read_bytes()
    fields = json.loads(raw)
    roles = ("owner", "runtime", "migration") if mode == "source" else ("owner",)
    require(set(fields) == {"mode", "dataset", "target", *roles} and fields["mode"] == mode
            and fields["dataset"] == dataset and fields["target"] == resource.name
            and all(isinstance(fields[k], str) and re.fullmatch(r"[A-Za-z0-9_-]{64}", fields[k])
                    for k in roles) and len({fields[k] for k in roles}) == len(roles),
            "Expected only generated synthetic management input")
    return Manager("trip-agent-manager-" + resource.nonce, resource.container_id, resource.name,
                   {**resource.labels, "io.tripplanner.management": mode}, agent_id, path,
                   hashlib.sha256(raw).hexdigest(), mode, dataset)


def manager_args(manager):
    # Create first, then inspect before start. No host socket or host network.
    labels = [piece for k, v in sorted(manager.labels.items()) for piece in ("--label", k + "=" + v)]
    return ["docker", "container", "create", "--pull=never", "--name", manager.name,
            "--network", "container:" + manager.pg_id, "--user", "appuser", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges=true",
            "--memory", "256m", "--cpus", "0.5", "--pids-limit", str(PIDS),
            "--mount", f"type=bind,source={manager.input_file},target={INPUT},readonly",
            "--tmpfs", OUTPUT + ":" + TMPFS, "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "PYTHONUNBUFFERED=1", *labels, "--workdir", "/app",
            "--entrypoint", "python", manager.image, *manager.command()]


def own_manager(obj, manager):
    cfg = obj.get("Config") or {}
    host = obj.get("HostConfig") or {}
    net = obj.get("NetworkSettings") or {}
    mounts = obj.get("Mounts") or []
    labels = cfg.get("Labels") or {}
    binds = [m for m in mounts if m.get("Type") == "bind"]
    optional_tmpfs = [m for m in mounts if m.get("Type") == "tmpfs"]
    return (
        exact_id(obj.get("Id")) and (manager.container_id is None or obj["Id"] == manager.container_id)
        and obj.get("Name") == "/" + manager.name and obj.get("Image") == manager.image
        and all(labels.get(k) == v for k, v in manager.labels.items())
        and not labels.get("com.docker.compose.project")
        and cfg.get("User") == "appuser" and cfg.get("WorkingDir") == "/app"
        and cfg.get("Entrypoint") == ["python"] and cfg.get("Cmd") == manager.command()
        and host.get("NetworkMode") == "container:" + manager.pg_id
        and host.get("PortBindings") in (None, {}) and not any((net.get("Ports") or {}).values())
        and not (net.get("Networks") or {})
        and host.get("Privileged") is False and host.get("ReadonlyRootfs") is True
        and set(host.get("CapDrop") or []) == {"ALL"} and not host.get("CapAdd")
        and set(host.get("SecurityOpt") or []) in ({"no-new-privileges"}, {"no-new-privileges=true"})
        and host.get("Memory") == MEMORY and host.get("NanoCpus") == CPUS
        and host.get("PidsLimit") == PIDS and not host.get("Devices") and not host.get("DeviceRequests")
        and host.get("PidMode") in (None, "") and host.get("IpcMode") != "host"
        and not host.get("VolumesFrom") and not host.get("Binds")
        and host.get("Tmpfs") == {OUTPUT: TMPFS}
        and len(binds) == 1 and len(optional_tmpfs) <= 1 and len(mounts) == len(binds) + len(optional_tmpfs)
        and binds[0].get("Destination") == INPUT and binds[0].get("Source") == str(manager.input_file)
        and binds[0].get("RW") is False
        and all(m.get("Destination") == OUTPUT for m in optional_tmpfs)
    )


def observe_pg(standard, backup, resource, image_id):
    obj = backup.run_json(standard, ["docker", "container", "inspect", resource.container_id])
    network = backup.run_json(standard, ["docker", "network", "inspect", resource.network_id])
    volume = backup.run_json(standard, ["docker", "volume", "inspect", resource.volume])
    require(backup.own_container(obj, resource, image_id) and obj.get("State", {}).get("Running") is True
            and backup.own_network(network, resource, empty=False) and backup.own_volume(volume, resource),
            "Expected exact running sole-member own PG fixture, no host port")
    return obj


def create_pg(standard, backup, resource, image_id, password):
    """Reuse original fixture resource contract, expressly no relay/listener."""
    labels = backup.label_args(resource)
    resource.network_attempted = True
    network = standard.run(["docker", "network", "create", "--internal", *labels, resource.network],
                           timeout=30).stdout.decode().strip()
    require(exact_id(network), "Expected exact private network ID")
    resource.network_id = network
    require(backup.own_network(backup.run_json(standard, ["docker", "network", "inspect", network]),
                               resource, empty=True), "Own new private network differs")
    resource.volume_attempted = True
    volume = standard.run(["docker", "volume", "create", *labels, resource.volume],
                          timeout=30).stdout.decode().strip()
    require(volume == resource.volume and backup.own_volume(
        backup.run_json(standard, ["docker", "volume", "inspect", volume]), resource), "Own new data volume differs")
    resource.container_attempted = True
    process = standard.start_postgres(["-d", "--pull=never", "--name", resource.name,
                            "--network", resource.network, *labels, "--memory", "768m", "--cpus", "1.5",
                            "--mount", "type=volume,source=" + resource.volume + ",target=/var/lib/postgresql/data"],
                            image_id, "trip", password)
    if backup.resource_exists(standard, "container", resource.name):
        obj = backup.run_json(standard, ["docker", "container", "inspect", resource.name])
        require(backup.own_container(obj, resource, image_id), "Own new PG container differs")
        resource.container_id = obj["Id"]
    require(process.returncode == 0 and process.stdout.decode().strip() == resource.container_id,
            "Own new PG start failed")
    observe_pg(standard, backup, resource, image_id)
    for _ in range(75):
        ready = standard.run(["docker", "exec", resource.container_id, "pg_isready",
                              "-h", "127.0.0.1", "-U", "trip", "-d", "postgres"], check=False, timeout=6)
        if ready.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("Synthetic PG did not become ready")
    observe_pg(standard, backup, resource, image_id)


def cluster_identity(standard, resource, *, virgin):
    # Same fixed trusted local server, never a caller-supplied hostname/SQL.
    query = """SELECT json_build_object('id',system_identifier::text,'server',current_setting('server_version_num')::int,
      'db',current_database(),'owner',current_user,
      'agent_db',(SELECT count(*) FROM pg_database WHERE datname='trip_agent'),
      'roles',(SELECT count(*) FROM pg_roles WHERE rolname IN ('trip_agent_runtime','trip_agent_migrator')))
      FROM pg_control_system()"""
    result = standard.run(["docker", "exec", resource.container_id, "psql", "-X", "-At", "-v",
                           "ON_ERROR_STOP=1", "-U", "trip", "-d", "postgres", "-c", query], timeout=20)
    value = json.loads(result.stdout)
    require(re.fullmatch(r"[0-9]+", value["id"]) and value["server"] == 170012
            and value["db"] == "postgres" and value["owner"] == "trip"
            and (value["agent_db"], value["roles"]) == ((0, 0) if virgin else (1, 2)),
            "Cluster identity or virgin target differs")
    return value


def cleanup_manager(standard, backup, manager):
    if not manager.attempted:
        return True
    try:
        if not backup.resource_exists(standard, "container", manager.name):
            return True
        obj = backup.run_json(standard, ["docker", "container", "inspect", manager.name])
        require(own_manager(obj, manager), "Uncertain manager cleanup identity")
        # Never remove unrelated objects or use prune. No forced volume/image removal.
        result = standard.run(["docker", "container", "rm", "-f", obj["Id"]], timeout=60, check=False)
        return result.returncode == 0 and not backup.resource_exists(standard, "container", manager.name)
    except Exception:
        return False


def confirm_no_foreign_pg_references(standard, backup, resource):
    """Successful exact full listing; failed/unknown inspection must not be absence."""
    try:
        ids = standard.run(["docker", "container", "ls", "-a", "-q", "--no-trunc"],
                           timeout=30).stdout.decode().splitlines()
        require(len(set(ids)) == len(ids) and all(exact_id(value) for value in ids),
                "Uncertain fixture reference inventory")
        for value in ids:
            if value == resource.container_id:
                continue
            obj = backup.run_json(standard, ["docker", "container", "inspect", value])
            require(obj.get("Id") == value, "Reference observation identity differs")
            host = obj.get("HostConfig") or {}
            mode = host.get("NetworkMode")
            require(isinstance(mode, str), "Unknown container namespace metadata")
            if mode.startswith("container:"):
                other = mode.removeprefix("container:")
                if (other == resource.name or other == "/" + resource.name
                        or (resource.container_id and resource.container_id.startswith(other))):
                    return False
            networks = (obj.get("NetworkSettings") or {}).get("Networks") or {}
            if resource.network in networks or (resource.network_id and any(
                    item.get("NetworkID") == resource.network_id for item in networks.values())):
                return False
            if any(m.get("Type") == "volume" and m.get("Name") == resource.volume
                   for m in obj.get("Mounts") or []):
                return False
        return True
    except Exception:
        return False


def run_manager(standard, backup, manager, resource, pg_image):
    observe_pg(standard, backup, resource, pg_image)
    require(not backup.resource_exists(standard, "container", manager.name),
            "Manager name must be absent before create")
    require(hashlib.sha256(manager.input_file.read_bytes()).hexdigest() == manager.input_sha256,
            "Synthetic input changed")
    manager.attempted = True
    created = standard.run(manager_args(manager), timeout=60, check=False)
    if backup.resource_exists(standard, "container", manager.name):
        obj = backup.run_json(standard, ["docker", "container", "inspect", manager.name])
        require(own_manager(obj, manager), "Manager creation identity differs")
        manager.container_id = obj["Id"]
    require(created.returncode == 0 and created.stdout.decode().strip() == manager.container_id
            and manager.container_id is not None, "Manager create failed")
    observe_pg(standard, backup, resource, pg_image)
    require(hashlib.sha256(manager.input_file.read_bytes()).hexdigest() == manager.input_sha256,
            "Synthetic input changed before start")
    result = standard.run(["docker", "container", "start", "-a", manager.container_id],
                          timeout=180, check=False)
    observed = backup.run_json(standard, ["docker", "container", "inspect", manager.container_id])
    require(own_manager(observed, manager) and observed.get("State", {}).get("Running") is False
            and observed.get("State", {}).get("ExitCode") == 0
            and result.returncode == 0 and len(result.stdout) <= 4096, "Isolated management process failed")
    body = json.loads(result.stdout)
    require(set(body) == {"mode", "nonroot", "pure_libpq", "result"} and body["mode"] == manager.mode
            and body["nonroot"] is True and body["pure_libpq"] is True and isinstance(body["result"], dict),
            "Actual isolated management contract differs")
    require(cleanup_manager(standard, backup, manager), "Manager cleanup not confirmed")
    observe_pg(standard, backup, resource, pg_image)
    return body["result"]


def private_input(root, name, data):
    path = root / name
    with path.open("x", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(data, stream, sort_keys=True)
    # The parent is 0700 in a private ephemeral hosted job. Only the exact
    # individually mounted *synthetic* file is readable by the nonroot appuser.
    path.chmod(0o444)
    return path


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def bounded_dump_stdout(process):
    """Only a newly started own child; retain at most MAX_DUMP_BYTES."""
    deadline = time.monotonic() + DUMP_TIMEOUT_SECONDS
    content = bytearray()
    try:
        require(process.stdout is not None, "Own dump pipe unavailable")
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                require(remaining > 0, "Own synthetic dump timed out")
                require(bool(selector.select(remaining)), "Own synthetic dump timed out")
                # One sentinel byte beyond the remaining accepted capacity is
                # enough to reject. Never append that byte or write spill data.
                chunk = os.read(process.stdout.fileno(), min(65536, MAX_DUMP_BYTES - len(content) + 1))
                if not chunk:
                    break
                require(len(chunk) <= MAX_DUMP_BYTES - len(content), "Own synthetic dump exceeded byte limit")
                content.extend(chunk)
        remaining = deadline - time.monotonic()
        require(remaining > 0 and process.wait(timeout=remaining) == 0 and bool(content),
                "Own synthetic dump did not complete successfully")
        return content
    except BaseException:
        # The caller created this precise child, not a generic process search.
        # Do not treat a kill/wait failure as successful completion or write.
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        raise
    finally:
        if process.stdout is not None:
            process.stdout.close()


def capture_synthetic_dump(container_id):
    require(exact_id(container_id), "Expected exact own synthetic source container")
    child = subprocess.Popen(["docker", "exec", container_id, "pg_dump", "-U", "trip",
                              "-d", "trip_agent", "-Fc", "--no-owner", "--no-acl"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return bounded_dump_stdout(child)


def exclusive_private_bytes(path, content, limit):
    require(isinstance(content, (bytes, bytearray)) and 0 < len(content) <= limit,
            "Expected bounded nonempty verified synthetic output")
    # The caller supplies the exact filename inside its newly allocated 0700
    # directory. Original restore_data requires actual Path-backed inputs.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        require(stream.write(content) == len(content), "Synthetic private output write incomplete")


def restore_contract(source, target, report):
    return (source == target and source.get("binary_copy_exact") is True
            and len(source.get("fingerprints", {})) == 13
            and source.get("marker", {}).get("enrollment_state") == "fresh_ready"
            and report.get("all_binary_table_fingerprints_verified") is True
            and report.get("table_count") == 13
            and report.get("rows_verified") == sum(v["rows"] for v in source["fingerprints"].values()))


def actual(standard, helpers, head, root, summary):
    pg = helpers.borrowed_image(helpers.run_json(standard, ["docker", "image", "inspect", PG_TAG]), head)
    agent = helpers.borrowed_image(helpers.run_json(standard, ["docker", "image", "inspect", AGENT_TAG]), head)
    require(pg[0] != agent[0] and pg[0] == os.environ["TRIP_STANDARD_PG_IMAGE_ID"]
            and agent[0] == os.environ["TRIP_STANDARD_AGENT_IMAGE_ID"],
            "Expected the exact distinct images built by this job")
    summary["borrowed_images"] = {"pg": pg, "agent": agent}
    source, target = helpers.resource_pair(os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"],
                                           secrets.token_hex(6), secrets.token_hex(6))
    managers = {}
    success = False
    sys.path.insert(0, str(ROOT / "backend"))
    sys.path.insert(0, str(ROOT / "backend" / "scripts"))
    from scripts import backup_agent_database as operations
    try:
        helpers.preflight(standard, (source, target))
        for resource in (source, target):
            require(not helpers.resource_exists(standard, "container", "trip-agent-manager-" + resource.nonce),
                    "All manager names must initially be absent")
        passwords = [secrets.token_urlsafe(48) for _ in range(4)]
        require(len(set(passwords)) == 4, "Distinct synthetic credentials required")
        for resource, password in ((source, passwords[0]), (target, passwords[1])):
            create_pg(standard, helpers, resource, pg[0], password)
        require(source.container_id != target.container_id and source.network_id != target.network_id
                and source.volume != target.volume, "Physical fixture resources must differ")
        first = cluster_identity(standard, source, virgin=True)
        second = cluster_identity(standard, target, virgin=True)
        require(first["id"] != second["id"], "Physical cluster system identifiers must differ")
        summary["distinct_clusters"] = True
        dataset = "synthetic-trip-agent-management:" + source.nonce
        for resource, mode, password in ((source, "source", passwords[0]), (target, "target", passwords[1])):
            inputs = {"mode": mode, "dataset": dataset, "target": resource.name, "owner": password}
            if mode == "source":
                inputs.update(runtime=passwords[2], migration=passwords[3])
            path = private_input(root, resource.nonce + "-manager.json", inputs)
            managers[mode] = manager_for(resource, agent[0], path, mode, dataset, root)
        provision = run_manager(standard, helpers, managers["source"], source, pg[0])
        require(provision == {"schema_version": 1, "schema_sha256": standard.sha(
                    ROOT / "backend/app/storage/migrations/001_agent_storage.sql"), "postgres":"17.12",
                    "pgvector":"1.0.0","enrollment_state":"fresh_ready","mode":"fresh","created_new_database":True},
                "Actual normal source fresh provisioning differs")
        observe_pg(standard, helpers, source, pg[0])
        operations.require_no_other_agent_clients(source.container_id, "trip")
        before = operations.observe(source.container_id, "trip", dataset)
        require(len(before["fingerprints"]) == 13 and before["fingerprints"]["budget_counter"]["rows"] == 4,
                "Expected actual synthetic ledger and 13-table source")
        dump = root / "agent-database.dump"
        observe_pg(standard, helpers, source, pg[0])
        content = capture_synthetic_dump(source.container_id)
        # Only after bounded capture and actual child success may the original
        # production restore_data receive its required private temporary file.
        exclusive_private_bytes(dump, content, MAX_DUMP_BYTES)
        del content
        require(operations.observe(source.container_id, "trip", dataset) == before,
                "Source changed during isolated backup")
        report_path = root / "agent-database-summary.json"
        exclusive_private_bytes(report_path, (json.dumps(before, sort_keys=True) + "\n").encode("utf-8"),
                                MAX_SUMMARY_BYTES)
        record = {"profile":"pgvector-agent-v1","database":"trip_agent","dump":dump.name,
                  "summary":report_path.name,"table_count":13,"dump_sha256":sha(dump),
                  "summary_sha256":sha(report_path)}
        manifest = {"agent_database":record,"sha256":{dump.name:sha(dump),report_path.name:sha(report_path)}}
        observe_pg(standard, helpers, target, pg[0])
        require(cluster_identity(standard, target, virgin=True) == second, "Virgin target changed before restore")
        report = operations.restore_data(root, manifest, target.container_id, "trip")
        require(restore_contract(before, operations.observe(target.container_id, "trip", dataset), report),
                "Restored synthetic 13-table fingerprint differs")
        roles = run_manager(standard, helpers, managers["target"], target, pg[0])
        require(roles == {"new_roles_created":True,"actual_runtime_and_migration_readonly_verified":True,
                          "runtime_cannot_change_enrollment_receipt":True,"private_clone_credentials_only":True,
                          "agent_service_startup_verified":False}, "Original restore_roles result differs")
        observe_pg(standard, helpers, source, pg[0])
        observe_pg(standard, helpers, target, pg[0])
        require(operations.observe(source.container_id, "trip", dataset) == before
                and operations.observe(target.container_id, "trip", dataset) == before
                and cluster_identity(standard, source, virgin=False)["id"] == first["id"]
                and cluster_identity(standard, target, virgin=False)["id"] == second["id"]
                and sha(dump) == record["dump_sha256"] and sha(report_path) == record["summary_sha256"],
                "Source/restore/receipt identity changed")
        summary.update(tables=13, synthetic_rows=report["rows_verified"], exact_fingerprints=True,
                       original_roles_verified=True, no_agent_startup=True)
        success = True
    finally:
        # If a manager wasn't confirmed gone, do not tear down its PG/resources.
        clean = {}
        for mode, resource in (("target", target), ("source", source)):
            mgr = managers.get(mode)
            clean[mode + "_manager"] = mgr is None or cleanup_manager(standard, helpers, mgr)
            try:
                if clean[mode + "_manager"] and confirm_no_foreign_pg_references(standard, helpers, resource):
                    result, errors = helpers.cleanup_one(standard, resource, pg[0])
                    clean[mode + "_pg"] = all(result.values()) and errors == 0
                else:
                    clean[mode + "_pg"] = False
            except Exception:
                clean[mode + "_pg"] = False
        for key, tag, expected in (("borrowed_pg", PG_TAG, pg), ("borrowed_agent", AGENT_TAG, agent)):
            try:
                clean[key] = helpers.borrowed_image(
                    helpers.run_json(standard, ["docker", "image", "inspect", tag]), head) == expected
            except Exception:
                clean[key] = False
        summary["cleanup"] = clean
    return success and all(clean.values())


def main():
    summary = {"scope":"synthetic_management_transport_only","passed":False,
               "full_joint_restore":False,"publication_allowed":False}
    try:
        import agent_pg_storage_fixture as standard
        import agent_pg_backup_fixture as helpers
        head = standard.guard()
        require(os.environ.get("GITHUB_ACTOR") == os.environ.get("GITHUB_TRIGGERING_ACTOR") == "WangJinyangX"
                and os.environ.get("GITHUB_RUN_ATTEMPT") == "1", "Only owner first hosted attempt")
        # Both helper and original restore/provision code must be committed at actual S.
        paths = ["tools/operations/agent_pg_management_fixture.py", "tools/operations/agent_pg_storage_fixture.py",
                 "tools/operations/agent_pg_backup_fixture.py", "backend/scripts/backup_agent_database.py",
                 "backend/scripts/provision_agent_database.py", "backend/app/storage"]
        require(standard.run(["git","diff","--quiet","HEAD","--",*paths],check=False,timeout=30).returncode == 0,
                "Exact reviewed source differs")
        for path in paths[:-1]:
            require(standard.run(["git","ls-files","--error-unmatch","--",path],check=False,timeout=30).returncode == 0,
                    "Expected tracked actual helper")
        runner = Path(os.environ["RUNNER_TEMP"]).absolute()
        require(runner.resolve() == runner and runner.is_dir() and not runner.is_symlink(),
                "Expected ordinary private hosted temp root")
        with tempfile.TemporaryDirectory(prefix="trip-agent-management-", dir=runner) as directory:
            root = Path(directory)
            root.chmod(0o700)
            summary["passed"] = actual(standard, helpers, head, root, summary)
    except Exception:
        # No raw exception, Docker logs, credentials or dataset source rows.
        summary["failure_kind"] = "management_transport_or_identity_failure"
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
