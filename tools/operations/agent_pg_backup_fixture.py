"""Hosted CI-only, two separate synthetic PG backup/restore fixtures.

Uses the already built immutable PostgreSQL role and the existing reviewed
single-fixture loopback implementation; introduces no new relay or configurable
network endpoint. No host port publication, external service, daily project,
real data or paid API. Only the exact backup integration test is executed.
The local --self-test path uses pure metadata and test-count fixtures.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
IMAGE_TAG = "trip-planner-postgres:17.12-pgvector1.0.0"
TEST = "tests/operations/test_agent_database_backup_integration.py"
TEST_NAMES = frozenset({
    "test_explicit_two_server_backup_fixture_guard_does_not_open_credentials",
    "test_backup_rehearsal_source_is_only_the_independent_synthetic_fixture",
    "test_real_pg_two_independent_servers_roundtrip_exact_agent_backup",
    "test_actual_resource_identity_guard_on_synthetic_metadata",
})
PREFIX = "AGENT_DB_BACKUP_TEST_"
FIXTURE_LABEL = "org.tripplanner.fixture"
RUN_LABEL = "io.tripplanner.synthetic-run"
OTHER_PREFIXES = (
    "AGENT_DB_TEST_", "AGENT_DB_IMPORT_TEST_", "AGENT_DB_FINALIZE_TEST_",
    "AGENT_DB_RAG_TEST_", PREFIX,
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@dataclass
class Resources:
    nonce: str
    name: str
    volume: str
    network: str
    run_label: str
    fixture_label: str
    network_attempted: bool = False
    volume_attempted: bool = False
    container_attempted: bool = False
    network_id: str | None = None
    container_id: str | None = None
    relay: object | None = None

    @property
    def labels(self):
        return {RUN_LABEL: self.run_label, FIXTURE_LABEL: self.fixture_label}


def resource_pair(runid, source_nonce, target_nonce):
    """Derive only the two exact private test resource identities."""
    require(re.fullmatch(r"[0-9]+-[0-9]+", runid) is not None,
            "Expected approved hosted run and attempt")
    require(source_nonce != target_nonce and all(
        re.fullmatch(r"[a-f0-9]{12}", nonce) for nonce in (source_nonce, target_nonce)),
        "Expected two independent synthetic fixture nonces")
    return (
        Resources(source_nonce, "trip-agent-backup-src-" + source_nonce,
                  "trip-agent-backup-src-data-" + source_nonce,
                  "trip-agent-backup-src-net-" + source_nonce,
                  runid + "-backup-" + source_nonce, "agent-db-backup-" + source_nonce),
        Resources(target_nonce, "trip-final-restore-pg-" + target_nonce,
                  "trip-final-restore-data-" + target_nonce,
                  "trip-final-restore-" + target_nonce,
                  runid + "-backup-" + target_nonce, "agent-db-backup-" + target_nonce),
    )


def borrowed_image(obj, head):
    image_id = obj.get("Id", "")
    labels = obj.get("Config", {}).get("Labels") or {}
    layers = obj.get("RootFS", {}).get("Layers") or []
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is not None
            and obj.get("Os") == "linux" and obj.get("Architecture") == "amd64"
            and labels.get("org.opencontainers.image.revision") == head
            and bool(layers) and all(re.fullmatch(r"sha256:[a-f0-9]{64}", layer) for layer in layers),
            "Existing fixed role or source/image identity differs")
    return image_id, hashlib.sha256(json.dumps(layers, separators=(",", ":")).encode()).hexdigest()


def fixture_matches(labels, resources):
    return all((labels or {}).get(key) == value for key, value in resources.labels.items())


def own_container(obj, resources, image_id):
    network = obj.get("NetworkSettings", {}).get("Networks") or {}
    mounts = obj.get("Mounts") or []
    labels = obj.get("Config", {}).get("Labels") or {}
    return (
        re.fullmatch(r"[0-9a-f]{64}", obj.get("Id", "")) is not None
        and (resources.container_id is None or resources.container_id == obj["Id"])
        and obj.get("Name") == "/" + resources.name and obj.get("Image") == image_id
        and fixture_matches(labels, resources) and not labels.get("com.docker.compose.project")
        and obj.get("HostConfig", {}).get("NetworkMode") == resources.network
        and obj.get("HostConfig", {}).get("PortBindings") in (None, {})
        and not any((obj.get("NetworkSettings", {}).get("Ports") or {}).values())
        and set(network) == {resources.network}
        and (resources.network_id is None or network[resources.network].get("NetworkID") == resources.network_id)
        and len(mounts) == 1 and mounts[0].get("Type") == "volume"
        and mounts[0].get("Name") == resources.volume and mounts[0].get("RW") is True
        and mounts[0].get("Destination") == "/var/lib/postgresql/data"
    )


def own_volume(obj, resources):
    return obj.get("Name") == resources.volume and fixture_matches(obj.get("Labels"), resources)


def own_network(obj, resources, *, empty):
    members = obj.get("Containers") or {}
    return (
        obj.get("Name") == resources.network
        and re.fullmatch(r"[0-9a-f]{64}", obj.get("Id", "")) is not None
        and (resources.network_id is None or resources.network_id == obj["Id"])
        and obj.get("Internal") is True and fixture_matches(obj.get("Labels"), resources)
        and (not members if empty else set(members) == {resources.container_id})
    )


def test_counts(raw):
    """Return only counts and the exact known test names; never raw XML text."""
    root = ET.fromstring(raw)
    cases = list(root.iter("testcase"))
    names = [case.get("name", "") for case in cases]
    require(len(cases) == 4 and frozenset(names) == TEST_NAMES,
            "Actual runner did not report exactly all four independent test identities")
    result = {"passed": 0, "skipped": 0, "failed": 0, "errors": 0, "failed_tests": []}
    for case in cases:
        tags = {child.tag for child in case if child.tag in {"skipped", "failure", "error"}}
        require(len(tags) <= 1, "Unexpected test verdict shape")
        if "skipped" in tags:
            result["skipped"] += 1
        elif "failure" in tags:
            result["failed"] += 1
            result["failed_tests"].append(case.get("name"))
        elif "error" in tags:
            result["errors"] += 1
            result["failed_tests"].append(case.get("name"))
        else:
            result["passed"] += 1
    result["failed_tests"].sort()
    return result


def actual_guard():
    # Lazy import: the local pure path never imports or invokes a socket
    # listener or Docker helper. Reuse the prior reviewed hosted fixture's
    # fixed guards and narrow own-database transport exactly.
    import agent_pg_storage_fixture as standard
    head = standard.guard()
    for path in (
        "tools/operations/agent_pg_backup_fixture.py",
        "tools/operations/agent_pg_storage_fixture.py",
        "backend/" + TEST,
        "backend/scripts/backup_agent_database.py",
        "backend/scripts/provision_agent_database.py",
    ):
        index = standard.run(["git", "ls-files", "--error-unmatch", "--", path], check=False, timeout=30)
        difference = standard.run(["git", "diff", "--quiet", "HEAD", "--", path], check=False, timeout=30)
        require(index.returncode == 0 and index.stdout.decode().strip() == path and difference.returncode == 0,
                "Checked-out fixture or independent test code differs from the exact CI source")
    return standard, head


def run_json(standard, args):
    obj = json.loads(standard.run(args, timeout=40).stdout)
    require(isinstance(obj, list) and len(obj) == 1 and isinstance(obj[0], dict),
            "Expected one exact owned test resource observation")
    return obj[0]


def resource_exists(standard, kind, name):
    # Successful read-only listing, not the assumption that arbitrary failed
    # inspect means absence. No names from unrelated resources are emitted.
    if kind == "container":
        args = ["docker", "container", "ls", "-a", "--format", "{{.Names}}"]
    elif kind == "network":
        args = ["docker", "network", "ls", "--format", "{{.Name}}"]
    elif kind == "volume":
        args = ["docker", "volume", "ls", "--format", "{{.Name}}"]
    else:
        raise RuntimeError("Unknown fixture resource type")
    names = standard.run(args, timeout=30).stdout.decode().splitlines()
    return name in names


def preflight(standard, pair):
    # Both complete name sets are ordinary absent resources before any
    # creation attempt is made.
    for item in pair:
        for kind, name in (("container", item.name), ("volume", item.volume), ("network", item.network)):
            require(not resource_exists(standard, kind, name), "Expected new independent fixture resources")


def label_args(resources):
    return [part for key, value in resources.labels.items() for part in ("--label", key + "=" + value)]


def create_one(standard, resources, image_id, envfile):
    labels = label_args(resources)
    resources.network_attempted = True
    network_id = standard.run(["docker", "network", "create", "--internal", *labels, resources.network],
                              timeout=30).stdout.decode().strip()
    require(re.fullmatch(r"[0-9a-f]{64}", network_id) is not None, "Unexpected network identity")
    resources.network_id = network_id
    network = run_json(standard, ["docker", "network", "inspect", network_id])
    require(own_network(network, resources, empty=True), "New fixture network ownership differs")
    resources.volume_attempted = True
    name = standard.run(["docker", "volume", "create", *labels, resources.volume],
                        timeout=30).stdout.decode().strip()
    require(name == resources.volume, "Unexpected new PG volume identity")
    require(own_volume(run_json(standard, ["docker", "volume", "inspect", name]), resources),
            "New fixture volume ownership differs")
    resources.container_attempted = True
    observation = standard.run([
        "docker", "run", "-d", "--pull=never", "--name", resources.name,
        "--network", resources.network, *labels, "--memory", "768m", "--cpus", "1.5",
        "--mount", "type=volume,source=" + resources.volume + ",target=/var/lib/postgresql/data",
        "--env-file", str(envfile), image_id,
    ], timeout=90, check=False)
    if resource_exists(standard, "container", resources.name):
        observed = run_json(standard, ["docker", "container", "inspect", resources.name])
        require(own_container(observed, resources, image_id), "New fixture container ownership differs")
        resources.container_id = observed["Id"]
    require(observation.returncode == 0 and resources.container_id is not None
            and observation.stdout.decode().strip() == resources.container_id,
            "Exact independent fixture container did not start")
    # Existing R3 helper verifies the actual own container, internal network,
    # single membership and endpoint from Docker metadata. The only listener
    # constructed is that existing own local test transport.
    address = standard.owned_internal_address(
        observed, resources.network_id, resources.network, resources.run_label, resources.name, image_id)
    probe = standard.run(["docker", "port", resources.container_id, "5432/tcp"], check=False, timeout=10)
    require(probe.returncode != 0, "Fixture must not publish a Docker host port")
    for _ in range(75):
        ready = standard.run(["docker", "exec", resources.container_id, "pg_isready",
                              "-h", "127.0.0.1", "-U", "trip", "-d", "postgres"],
                             check=False, timeout=6)
        if ready.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("Isolated synthetic PostgreSQL did not become ready")
    # Revalidate immediately before opening the existing narrow transport.
    observed = run_json(standard, ["docker", "container", "inspect", resources.container_id])
    require(own_container(observed, resources, image_id), "Fixture identity changed before local connection")
    require(standard.owned_internal_address(
        observed, resources.network_id, resources.network, resources.run_label, resources.name, image_id)
        == address, "Fixture endpoint changed before local connection")
    resources.relay = standard.FixtureLoopback(address)
    require(type(resources.relay.port) is int and 1024 <= resources.relay.port <= 65535,
            "Expected a private ephemeral fixture port")
    return resources.relay.port


def cluster_identity(standard, resources, owner_dsn):
    """Confirm the exact independent cluster through its two expected read views."""
    import psycopg
    from psycopg.rows import dict_row
    query = """SELECT current_database() AS db,current_user AS role,
        current_setting('server_version_num')::int AS version,
        (SELECT system_identifier::text FROM pg_catalog.pg_control_system()) AS cluster,
        (SELECT count(*) FROM pg_database WHERE datname='trip_agent') AS agent_db,
        (SELECT count(*) FROM pg_roles WHERE rolname IN ('trip_agent_runtime','trip_agent_migrator')) AS roles"""
    own = json.loads(standard.run(
        ["docker", "exec", resources.container_id, "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
         "-U", "trip", "-d", "postgres", "-c", "SELECT row_to_json(t) FROM (" + query + ") t"],
        timeout=20).stdout)
    with psycopg.connect(owner_dsn, row_factory=dict_row, connect_timeout=5) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        local = connection.execute(query).fetchone()
    require(own == local and local["db"] == "postgres" and local["role"] == "trip"
            and local["version"] == 170012 and bool(local["cluster"])
            and local["agent_db"] == 0 and local["roles"] == 0,
            "Loopback must match the exact pristine synthetic cluster")
    return local["cluster"]


def cleanup_one(standard, resource, image_id):
    """Refuse unrelated or changed resources; exact attempted names only."""
    result = {"loopback": True, "container": True, "volume": True, "network": True}
    errors = 0
    if resource.relay is not None:
        try:
            result["loopback"] = bool(resource.relay.close())
            errors = resource.relay.error_count
        except Exception:
            result["loopback"] = False
    # Never remove a resource for which no creation was attempted, including
    # a pre-existing resource causing the preflight to stop.
    for kind, name, attempted in (
        ("container", resource.name, resource.container_attempted),
        ("volume", resource.volume, resource.volume_attempted),
        ("network", resource.network, resource.network_attempted),
    ):
        if not attempted:
            continue
        try:
            if not resource_exists(standard, kind, name):
                continue
            obj = run_json(standard, ["docker", kind, "inspect", name])
            if kind == "container":
                require(own_container(obj, resource, image_id), "Container cleanup identity differs")
                command = ["docker", "container", "rm", "-f", obj["Id"]]
            elif kind == "volume":
                require(own_volume(obj, resource), "Volume cleanup identity differs")
                command = ["docker", "volume", "rm", name]
            else:
                require(own_network(obj, resource, empty=True), "Network cleanup identity differs")
                command = ["docker", "network", "rm", obj["Id"]]
            removed = standard.run(command, check=False, timeout=60)
            result[kind] = removed.returncode == 0 and not resource_exists(standard, kind, name)
        except Exception:
            result[kind] = False
    return result, errors


def fixture(standard, head, runid, folder, summary):
    from psycopg import pq
    from psycopg.conninfo import make_conninfo
    import psycopg
    sys.path.insert(0, str(ROOT / "backend"))
    from app.storage.database import reject_ambient_connection_options
    reject_ambient_connection_options()
    require((psycopg.__version__, importlib.metadata.version("pgvector"), pq.__impl__) ==
            ("3.3.10", "0.5.1", "python"), "Expected the standard pinned pure Python PG driver")
    image = run_json(standard, ["docker", "image", "inspect", IMAGE_TAG])
    image_id, layers = borrowed_image(image, head)
    summary.update(borrowed_standard_image=True, actual_ordered_layers_sha256=layers, image_id=image_id)
    pair = resource_pair(runid, secrets.token_hex(6), secrets.token_hex(6))
    source, target = pair
    private = folder / ".local" / f"trip-agent-backup-test-{source.nonce}-{target.nonce}"
    private.mkdir(mode=0o700, parents=True, exist_ok=False)
    approved_dataset = "synthetic-trip-agent-backup-test:" + source.nonce
    cleanup = {}
    success = False
    try:
        summary["stage"] = "preflight_new_resource_identities"
        preflight(standard, pair)
        credentials = [secrets.token_urlsafe(48) for _ in range(4)]
        require(len(set(credentials)) == 4, "Expected distinct generated isolated credentials")
        owner_source, owner_target, runtime_password, migration_password = credentials
        source_env = standard.secret_file(private / "source-bootstrap.env",
            "POSTGRES_USER=trip\nPOSTGRES_DB=postgres\nPOSTGRES_PASSWORD=" + owner_source)
        target_env = standard.secret_file(private / "target-bootstrap.env",
            "POSTGRES_USER=trip\nPOSTGRES_DB=postgres\nPOSTGRES_PASSWORD=" + owner_target)
        summary["stage"] = "source_fixture"
        source_port = create_one(standard, source, image_id, source_env)
        summary["stage"] = "target_fixture"
        target_port = create_one(standard, target, image_id, target_env)
        require(source_port != target_port and source.container_id != target.container_id
                and source.network_id != target.network_id and source.volume != target.volume,
                "Fixture clusters must not share identities or local connections")
        source_admin = make_conninfo(host="127.0.0.1", port=source_port, dbname="postgres",
                                    user="trip", password=owner_source)
        target_admin = make_conninfo(host="127.0.0.1", port=target_port, dbname="postgres",
                                    user="trip", password=owner_target)
        summary["stage"] = "verified_independent_pristine_clusters"
        first_cluster = cluster_identity(standard, source, source_admin)
        second_cluster = cluster_identity(standard, target, target_admin)
        require(first_cluster != second_cluster, "Two independent physical PG clusters are required")
        summary.update(two_cluster_identities_distinct=True, both_owned_internal_endpoints=True,
                       no_docker_host_port_published=True, target_initially_virgin=True)
        admin_file = standard.secret_file(private / "source-provision-admin.dsn", source_admin)
        owner_file = standard.secret_file(private / "source-owner.dsn", make_conninfo(
            host="127.0.0.1", port=source_port, dbname="trip_agent", user="trip", password=owner_source))
        runtime_file = standard.secret_file(private / "source-runtime.dsn", make_conninfo(
            host="127.0.0.1", port=source_port, dbname="trip_agent", user="trip_agent_runtime",
            password=runtime_password))
        migration_file = standard.secret_file(private / "source-migration.dsn", make_conninfo(
            host="127.0.0.1", port=source_port, dbname="trip_agent", user="trip_agent_migrator",
            password=migration_password))
        target_owner = standard.secret_file(private / "target-owner.dsn", target_admin)
        summary["stage"] = "source_normal_legacy_provision"
        provision = standard.run([
            sys.executable, "-B", "-m", "scripts.provision_agent_database", "--mode", "legacy",
            "--admin-dsn", str(admin_file), "--runtime-dsn", str(runtime_file),
            "--migration-dsn", str(migration_file), "--host", "127.0.0.1",
            "--port", str(source_port), "--admin-role", "trip", "--database", "trip_agent",
            "--runtime-role", "trip_agent_runtime", "--migration-role", "trip_agent_migrator",
            "--dataset-id", approved_dataset,
        ], cwd=ROOT / "backend", env=os.environ, check=False, timeout=120)
        if provision.returncode:
            summary["failure_kind"] = "synthetic_source_provision"
            summary["provision_error_type"] = standard.provision_error_type(provision.stdout)
            return False
        evidence = json.loads(provision.stdout)
        schema_sha = standard.sha(ROOT / "backend/app/storage/migrations/001_agent_storage.sql")
        require(evidence["created_new_database"] is True and evidence["mode"] == "legacy"
                and evidence["enrollment_state"] == "legacy_pending" and evidence["schema_version"] == 1
                and evidence["postgres"] == "17.12" and evidence["pgvector"] == "1.0.0"
                and evidence["schema_sha256"] == schema_sha,
                "Actual production-style synthetic schema and enrollment differ")
        summary["actual_source_schema_sha256"] = schema_sha
        # The target is not provisioned, and must still have no Agent DB/roles.
        require(cluster_identity(standard, target, target_admin) == second_cluster,
                "Pristine target cluster changed before independent test")
        env = {key: value for key, value in os.environ.items() if not key.startswith(OTHER_PREFIXES)}
        for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_CURRENT_TEST"):
            env.pop(key, None)
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        values = {
            "DISPOSABLE": "1", "SOURCE_NONCE": source.nonce, "TARGET_NONCE": target.nonce,
            "SOURCE_CONTAINER_ID": source.container_id, "TARGET_CONTAINER_ID": target.container_id,
            "IMAGE_ID": image_id, "HOST": "127.0.0.1",
            "SOURCE_PORT": str(source_port), "TARGET_PORT": str(target_port),
            "DATASET_ID": approved_dataset, "OWNER_ROLE": "trip", "PGVECTOR_VERSION": "1.0.0",
            "FIXTURE_ROOT": str(private), "SOURCE_OWNER_DSN_FILE": str(owner_file),
            "SOURCE_MIGRATION_DSN_FILE": str(migration_file), "SOURCE_RUNTIME_DSN_FILE": str(runtime_file),
            "TARGET_OWNER_DSN_FILE": str(target_owner),
        }
        env.update({PREFIX + key: value for key, value in values.items()})
        summary["stage"] = "independent_actual_backup_test"
        junit = private / "test-verdict.xml"
        # Pytest output and XML are private synthetic diagnostics, never
        # emitted or uploaded by this helper. Only fixed test identities and
        # numeric outcomes leave the temporary directory.
        test = standard.run([
            sys.executable, "-B", "-m", "pytest", "-q", "--tb=no", "-p", "no:cacheprovider",
            "--confcutdir", "tests/operations", "--basetemp", str(private / "pytest"),
            "--junitxml", str(junit), TEST,
        ], cwd=ROOT / "backend", env=env, check=False, timeout=600)
        if not junit.is_file() or junit.is_symlink() or junit.stat().st_size > 1024 * 1024:
            summary["failure_kind"] = "exact_test_verdict_missing"
            return False
        counts = test_counts(junit.read_bytes())
        counts["exit"] = test.returncode
        summary["actual_test_counts"] = counts
        success = (test.returncode == 0 and counts["passed"] == 4 and counts["skipped"] == 0
                   and counts["failed"] == counts["errors"] == 0)
        if not success:
            summary["failure_kind"] = "actual_backup_integration"
        return success
    finally:
        # This runner owns only the two fixture resource sets. Close listeners
        # first and re-check exact labels/identities before each removal.
        transport_errors = 0
        for name, resource in (("target", target), ("source", source)):
            result, errors = cleanup_one(standard, resource, image_id)
            cleanup[name] = result
            transport_errors += errors
        try:
            borrowed = run_json(standard, ["docker", "image", "inspect", IMAGE_TAG])
            cleanup["borrowed_image_unchanged"] = borrowed_image(borrowed, head) == (image_id, layers)
        except Exception:
            cleanup["borrowed_image_unchanged"] = False
        summary.update(cleanup=cleanup, host_loopback_connection_errors=transport_errors)


def all_clean(value):
    return (isinstance(value, dict) and isinstance(value.get("source"), dict)
            and isinstance(value.get("target"), dict)
            and set(value["source"]) == set(value["target"]) == {"loopback","container","volume","network"}
            and all(value["source"].values()) and all(value["target"].values())
            and value.get("borrowed_image_unchanged") is True)


def main():
    summary = {"format": 1, "purpose": "standard_ci_independent_synthetic_agent_pg_backup_restore",
               "stage": "guard", "publication": False, "promotionAllowed": False,
               "real_pg_backup_tests_passed": 0, "raw_logs_exported": False}
    accepted = False
    try:
        standard, head = actual_guard()
        summary["sourceRevision"] = head
        runner_temp = Path(os.environ["RUNNER_TEMP"])
        require(runner_temp.is_absolute() and not runner_temp.is_symlink() and runner_temp.is_dir(),
                "Expected actual private hosted runner temp")
        with tempfile.TemporaryDirectory(prefix="trip-ci-pg-backup-", dir=runner_temp) as folder:
            accepted = fixture(standard, head, os.environ["GITHUB_RUN_ID"] + "-" + os.environ["GITHUB_RUN_ATTEMPT"],
                               Path(folder).resolve(strict=True), summary)
    except Exception as exc:
        accepted = False
        summary["errorType"] = type(exc).__name__
    if not all_clean(summary.get("cleanup")):
        accepted = False
        summary.setdefault("failure_kind", "fixture_cleanup_or_guard")
    elif summary.get("host_loopback_connection_errors") != 0:
        accepted = False
        summary["failure_kind"] = "private_fixture_transport"
    if accepted:
        summary["real_pg_backup_tests_passed"] = 1
        summary["stage"] = "passed_actual_fixture_and_cleanup"
    summary["outcome"] = "passed" if accepted else "failed"
    print(json.dumps(summary, sort_keys=True), flush=True)
    return 0 if accepted else 1


def self_test():
    """Pure contracts only. No Docker, DB, network, filesystem or subprocess calls."""
    source, target = resource_pair("123-1", "001122334455", "66778899aabb")
    assert source.name == "trip-agent-backup-src-001122334455"
    assert target.name == "trip-final-restore-pg-66778899aabb" and source.volume != target.volume
    assert source.network != target.network and source.fixture_label != target.fixture_label
    counters = 1
    try:
        resource_pair("123-1", source.nonce, source.nonce)
    except RuntimeError:
        counters += 1
    else:
        raise AssertionError("Duplicate fixture nonce accepted")
    head = "a" * 40
    image_id = "sha256:" + "b" * 64
    image = {"Id": image_id, "Os": "linux", "Architecture": "amd64",
             "Config": {"Labels": {"org.opencontainers.image.revision": head}},
             "RootFS": {"Layers": ["sha256:" + "c" * 64]}}
    assert borrowed_image(image, head)[0] == image_id
    counters += 1
    try:
        borrowed_image(image, "d" * 40)
    except RuntimeError:
        counters += 1
    else:
        raise AssertionError("Wrong image source accepted")
    source.network_id = "e" * 64
    source.container_id = "f" * 64
    container = {"Id": source.container_id, "Name": "/" + source.name, "Image": image_id,
                 "Config": {"Labels": source.labels},
                 "HostConfig": {"NetworkMode": source.network, "PortBindings": {}},
                 "NetworkSettings": {"Networks": {source.network: {"NetworkID": source.network_id}}, "Ports": {}},
                 "Mounts": [{"Type": "volume", "Name": source.volume, "RW": True,
                             "Destination": "/var/lib/postgresql/data"}]}
    volume = {"Name": source.volume, "Labels": source.labels}
    network = {"Name": source.network, "Id": source.network_id, "Internal": True,
               "Labels": source.labels, "Containers": {source.container_id: {}}}
    assert own_container(container, source, image_id)
    assert own_volume(volume, source) and own_network(network, source, empty=False)
    assert not own_network(network, source, empty=True)
    counters += 1
    assert not own_container({**container, "Image": "sha256:" + "d" * 64}, source, image_id)
    assert not own_volume({"Name": target.volume, "Labels": source.labels}, source)
    assert not own_network({**network, "Internal": False}, source, empty=False)
    counters += 1
    cases = "".join(f'<testcase name="{name}" />' for name in sorted(TEST_NAMES))
    good = test_counts(("<testsuite>" + cases + "</testsuite>").encode())
    assert good == {"passed": 4, "skipped": 0, "failed": 0, "errors": 0, "failed_tests": []}
    counters += 1
    test_name = "test_real_pg_two_independent_servers_roundtrip_exact_agent_backup"
    bad_cases = cases.replace(f'<testcase name="{test_name}" />',
                              f'<testcase name="{test_name}"><skipped /></testcase>')
    assert test_counts(("<testsuite>" + bad_cases + "</testsuite>").encode())["skipped"] == 1
    counters += 1
    try:
        test_counts(("<testsuite>" + cases + '<testcase name="unexpected" /></testsuite>').encode())
    except RuntimeError:
        counters += 1
    else:
        raise AssertionError("Unexpected test identity accepted")
    clean = {name: {kind: True for kind in ("loopback", "container", "volume", "network")}
             for name in ("source", "target")}
    clean["borrowed_image_unchanged"] = True
    assert all_clean(clean)
    clean["target"]["volume"] = False
    assert not all_clean(clean) and not all_clean(None)
    counters += 1
    # Exercise the real cleanup coordinator through a fake owned-resource
    # registry: it may remove only exact attempted identities, and refuses a
    # mismatched owner label. The fake never starts a process or connection.
    from types import SimpleNamespace
    class Registry:
        def __init__(self, objects):
            self.objects = objects
            self.deleted = []
        def run(self, args, **kwargs):
            assert args[0] == "docker"
            kind, action = args[1:3]
            records = self.objects[kind]
            if action == "ls":
                return SimpleNamespace(returncode=0, stdout="\n".join(records).encode())
            if action == "inspect":
                return SimpleNamespace(returncode=0, stdout=json.dumps([records[args[3]]]).encode())
            if action == "rm":
                if kind == "volume":
                    name = args[-1]
                else:
                    name = next(key for key, value in records.items() if value.get("Id") == args[-1])
                self.deleted.append((kind, name))
                del records[name]
                return SimpleNamespace(returncode=0, stdout=b"")
            raise AssertionError("Unexpected fake resource command")
    source.container_attempted = source.volume_attempted = source.network_attempted = True
    registry = Registry({"container": {source.name: container, "unrelated": {"Id": "unrelated"}},
                         "volume": {source.volume: volume, "unrelated": {}},
                         "network": {source.network: {**network, "Containers": {}}, "unrelated": {}}})
    outcome, transport = cleanup_one(registry, source, image_id)
    assert all(outcome.values()) and transport == 0
    assert registry.deleted == [("container", source.name), ("volume", source.volume), ("network", source.network)]
    assert all(set(item) == {"unrelated"} for item in registry.objects.values())
    counters += 1
    target.volume_attempted = True
    foreign = Registry({"container": {}, "volume": {target.volume: {"Name": target.volume, "Labels": source.labels}},
                        "network": {}})
    outcome, transport = cleanup_one(foreign, target, image_id)
    assert outcome["volume"] is False and not foreign.deleted and target.volume in foreign.objects["volume"]
    counters += 1

    print(json.dumps({"pure_self_test_groups": counters, "passed": counters,
                      "docker_or_pg_called": False, "publication": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        raise SystemExit(self_test())
    if sys.argv[1:]:
        raise SystemExit(2)
    raise SystemExit(main())
