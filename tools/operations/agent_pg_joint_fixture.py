"""Owner-only hosted integration of the normal V3 backup, restore and independent readback."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import subprocess
import sys
import tarfile
import tempfile
import time
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
SCRIPTS = BACKEND / "scripts"
CLIENT = Path(__file__).with_name("joint_business_client.py")
READBACK = "tests/operations/test_joint_database_restore_integration.py"
ROLES = ("agent", "postgres", "backend", "frontend")
IMAGE_NAMES = {"agent": "langchain-trip-planner-agent:latest",
               "postgres": "trip-planner-postgres:17.12-pgvector1.0.0",
               "backend": "langchain-trip-planner-backend:latest",
               "frontend": "langchain-trip-planner-frontend:latest"}


def require(value):
    if not value:
        raise RuntimeError("Joint fixture invariant failed")


def run(*args, cwd=ROOT, env=None, timeout=240):
    return subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True, capture_output=True).stdout


def docker(*args):
    return run("docker", *args)


def inspect(kind, identity):
    row, = json.loads(docker(kind, "inspect", identity))
    return row


def verify_images(revision):
    images = {}
    for role, name in IMAGE_NAMES.items():
        row = inspect("image", name)
        labels = row["Config"]["Labels"]
        require(row["Os"] == "linux" and row["Architecture"] == "amd64"
                and labels["org.opencontainers.image.revision"] == revision
                and labels["org.opencontainers.image.source"] == "https://github.com/WangJinyangX/langchain-trip-planner"
                and re.fullmatch("sha256:[a-f0-9]{64}", row["Id"]))
        images[role] = row["Id"]
    require(len(set(images.values())) == len(ROLES)
            and images["agent"] == os.environ["TRIP_STANDARD_AGENT_IMAGE_ID"]
            and images["postgres"] == os.environ["TRIP_STANDARD_PG_IMAGE_ID"])
    return images


def prepare(root, project, dataset, images):
    from prepare_java_deployment import _storage_environment, _storage_files, _write
    source = ROOT / "deploy/compose/validation/migration.yml"
    spec = json.loads(docker("compose", "-p", project, "-f", source, "config", "--format", "json"))
    services = spec["services"]
    require(set(services) == {*ROLES, "amap-fixture"})
    for role, service in services.items():
        service.pop("build", None)
        service.pop("ports", None)
        service["image"] = images["agent" if role == "amap-fixture" else role]
        service["pull_policy"] = "never"
        service["logging"] = {"driver": "none"}
    spec["networks"] = {"default": {"internal": True}}
    spec["volumes"] = {name: {} for name in ("migration_database", "migration_uploads", "runtime", "legacy")}
    # Leave Compose responsible for the isolated service names and ownership labels.
    config = root / "private"
    config.mkdir(mode=0o700)
    pg = services["postgres"]["environment"]
    business = services["backend"]["environment"]
    agent = services["agent"]["environment"]
    require(pg["POSTGRES_USER"] == "trip" and pg["POSTGRES_DB"] == "trip")
    owner = {"POSTGRES_USER": "trip", "POSTGRES_DB": "trip", "POSTGRES_PASSWORD": secrets.token_urlsafe(36)}
    _write(config / "postgres.env", owner)
    pg.update(owner)
    business.update(POSTGRES_PASSWORD=pg["POSTGRES_PASSWORD"], JWT_SECRET_KEY=secrets.token_urlsafe(48),
                    INTERNAL_SERVICE_KEY=secrets.token_urlsafe(48), DATASET_ID=dataset, DATASET_ENROLL_NEW="true")
    agent.update(DATASET_ID=dataset, DATASET_ENROLL_NEW="true", DATA_DIR="/app/runtime",
                 CHROMA_DIR="/app/data/chroma", VALIDATION_JOINT_PG="yes", RAG_ENABLED="true",
                 INTERNAL_SERVICE_KEY=business["INTERNAL_SERVICE_KEY"], VALIDATION_ROUTE_PAUSE_SECONDS="0",
                 EMBEDDING_BASE_URL="http://amap-fixture:9000/v1", EMBEDDING_MODEL="synthetic-3072",
                 EMBEDDING_API_KEY="fixture", EMBEDDING_DIMENSIONS="3072")
    services["amap-fixture"]["environment"]["VALIDATION_JOINT_PG"] = "yes"
    _storage_environment(agent)
    _storage_files(config, owner, business, agent, "fresh")
    uid = int(docker("run", "--rm", "--network=none", "--pull=never", "--user", "appuser",
                     "--entrypoint", "id", images["agent"], "-u"))
    require(uid > 0)
    secret_files = {"agent_runtime_dsn": "agent-db-runtime.dsn", "agent_migration_dsn": "agent-db-migration.dsn",
                    "agent_postgres_config": "postgres.env", "agent_embedding_identity": "agent-db-embedding.json"}
    if uid != os.getuid():
        for filename in secret_files.values():
            run("setfacl", "-m", f"u:{uid}:r--", config / filename)
    spec["secrets"] = {key: {"file": str(config / name)} for key, name in secret_files.items()}
    services["agent"].update(secrets=["agent_runtime_dsn"],
                             volumes=["runtime:/app/runtime", "legacy:/app/data/chroma",
                                      f"{SCRIPTS / 'fixtures'}:/app/scripts/fixtures:ro"])
    services["amap-fixture"]["volumes"] = [f"{SCRIPTS / 'fixtures'}:/app/scripts/fixtures:ro"]
    services["setup"] = {"image": images["agent"], "pull_policy": "never", "logging": {"driver": "none"},
                         "read_only": True, "security_opt": ["no-new-privileges:true"], "cap_drop": ["ALL"],
                         "command": ["python", "-B", "-m", "scripts.initialize_agent_storage"],
                         "secrets": list(secret_files), "env_file": [str(config / "agent-db-provision.env")]}
    # Compose receives generated values through its own process environment.
    # Only the supported storage setup and backup own private credential files.
    environment = {}
    for settings in (pg, business, agent):
        for key in ("POSTGRES_PASSWORD", "JWT_SECRET_KEY", "INTERNAL_SERVICE_KEY"):
            if key in settings:
                name = "TRIP_JOINT_" + key
                require(environment.setdefault(name, settings[key]) == settings[key])
                settings[key] = "${" + name + ":?missing isolated value}"
    path = root / "compose.json"
    path.write_text(json.dumps(spec), encoding="utf-8")

    def compose(*args):
        return run("docker", "compose", "-p", project, "-f", path, *args, env={**os.environ, **environment})
    return compose


def wait_for(fetch, limit=120):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        result = fetch()
        if result:
            return result
        time.sleep(.5)
    raise TimeoutError("Joint fixture timed out")


def observe_history(sql, database, trips):
    for row in trips:
        uid, rid, version = (row[k] for k in ("user_id", "record_id", "version"))
        require(all(type(v) is int and v > 0 for v in (uid, rid, version)))
        count = sql(database, "trip_agent", f"""
            SELECT count(*) FROM agent_storage.index_chunk c
            JOIN agent_storage.active_index a ON a.generation_id=c.generation_id AND a.family=c.family
            WHERE c.family='trip_history' AND c.history_user_id={uid} AND c.history_record_id={rid}
            AND c.dimensions=3072 AND (convert_from(c.metadata_canonical,'UTF8')::json)->>'record_version'='{version}'""")
        if int(count) == 0:
            return False
    return True


def populate(agent, database, receipt):
    from deployment_assets import sql
    # The HTTP client keeps its two owners and its reviewer in the isolated Agent.
    # Do not export access tokens, uploaded content or service logs.
    with subprocess.Popen(["docker", "exec", "-i", agent, "python", "-B", "-c", CLIENT.read_text(encoding="utf-8")],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as client:
        def receive(timeout):
            with selectors.DefaultSelector() as selector:
                selector.register(client.stdout, selectors.EVENT_READ)
                require(selector.select(timeout))
            return json.loads(client.stdout.readline(4096))

        def acknowledge(message):
            client.stdin.write(message + b"\n")
            client.stdin.flush()

        try:
            uid = receive(45)["reviewer"]
            require(type(uid) is int and uid > 0)
            # Same isolated reviewer enrollment as java_knowledge_smoke, followed by real review APIs.
            require(sql(database, "trip", f"UPDATE users SET is_admin=true WHERE id={uid} AND NOT is_admin RETURNING id")
                    .splitlines()[0] == str(uid))
            acknowledge(b"enrolled")
            receipt["stage"] = "three_persisted_trips"
            trips = receive(330)["before_delete"]
            require(len(trips) == 3)
            dates = [trip.pop("start") for trip in trips]
            receipt["stage"] = "three_current_indexes"
            wait_for(lambda: observe_history(sql, database, trips))
            acknowledge(b"indexed")
            receipt["stage"] = "review_and_publication"
            document = receive(210)["document"]
            require(client.wait(timeout=10) == 0)
        finally:
            if client.poll() is None:
                client.terminate()
    receipt["stage"] = "verify_delete_job"
    deleted = {k: trips[2][k] for k in ("user_id", "record_id")}
    query = (f"SELECT id FROM rag_sync_jobs WHERE record_id={deleted['record_id']} "
             f"AND user_id={deleted['user_id']} AND operation='delete' AND status='succeeded'")
    deleted["job_id"] = int(wait_for(lambda: sql(database, "trip", query)))
    return dict(retained=trips[0], other_owner=trips[1], deleted=deleted, document=document), dates


def peer(database_id, writers, network, image):
    database = inspect("container", database_id)
    net = inspect("network", network)
    mount, = database["Mounts"]
    require(database["Image"] == image and database["State"]["Running"]
            and not database["HostConfig"]["PortBindings"] and net["Internal"]
            and set(net["Containers"]) == {database_id}
            and mount["Type"] == "volume" and mount["Destination"] == "/var/lib/postgresql/data")
    for identity in writers.values():
        require(not inspect("container", identity)["State"]["Running"])
    return dict(container_id=database_id, writers=writers, network=network, network_id=net["Id"],
                volume=mount["Name"], network_members=[database_id])


def document_member(archive, digest):
    with tarfile.open(archive, "r:*") as stream:
        matches = [Path(member.name).as_posix() for member in stream if member.isfile()
                   and 0 < member.size <= 1024 * 1024
                   and hashlib.sha256(stream.extractfile(member).read()).hexdigest() == digest]
    member, = matches
    return member


def readback_failure(report):
    # Never print pytest output or a JUnit message, even on collection errors.
    if not report.is_file() or report.is_symlink() or report.stat().st_size > 1024 * 1024:
        return "missing_report"
    try:
        cases = ElementTree.parse(report).findall(".//testcase")
    except ElementTree.ParseError:
        return "invalid_report"
    if len(cases) != 1 or cases[0].get("name") != "test_actual_disposable_joint_restore_readback":
        return "unexpected_cases"
    failure = cases[0].find("failure")
    if failure is None:
        return "no_failure_detail"
    match = re.match(r"RuntimeError: Joint readback L([1-9][0-9]{0,3}) \("
                     r"(ValueError|RuntimeError|AssertionError|KeyError|TypeError|FileNotFoundError|PermissionError|"
                     r"CalledProcessError|TimeoutExpired|ImportError|ModuleNotFoundError)\) at ", failure.get("message", ""))
    return "L" + match[1] + "_" + match[2] if match else "unclassified_failure"


def readback(parent, work, spec, receipt):
    folder = parent / ("trip-joint-test-" + spec["source_nonce"] + "-" + spec["target_nonce"])
    require(not folder.exists() and not folder.is_symlink())
    folder.mkdir(mode=0o700)
    require(work.resolve(strict=True) == work and work.parent == parent and work.name.startswith("trip-joint-private-"))
    for role in ("backup", "restored"):
        require((work / role).resolve(strict=True) == work / role and (work / role).is_dir())
    descriptor = folder / "fixture.json"
    payload = json.dumps(spec, sort_keys=True).encode()
    descriptor.write_bytes(payload)
    env = dict(os.environ, AGENT_DB_JOINT_TEST_RUN="1", AGENT_DB_JOINT_TEST_DESCRIPTOR=str(descriptor),
               AGENT_DB_JOINT_TEST_DESCRIPTOR_SHA256=hashlib.sha256(payload).hexdigest())
    report = folder / "verdict.xml"
    # The independent checker requires the exact pair of nonces in its directory.
    # Both peers are stopped except for PostgreSQL. Restore the original bind
    # sources even on a failed check before any subsequent application start.
    moved = []
    try:
        for role in ("backup", "restored"):
            (work / role).rename(folder / role)
            moved.append(role)
        try:
            run(sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                "--basetemp", folder / "pytest", "--confcutdir", "tests/operations", "--junitxml", report,
                READBACK + "::test_actual_disposable_joint_restore_readback", cwd=BACKEND, env=env, timeout=360)
        except subprocess.CalledProcessError as exc:
            receipt["readback_exit"] = exc.returncode if exc.returncode in range(1, 7) else "other"
            receipt["readback_check"] = readback_failure(report)
            raise
        cases = ElementTree.parse(report).findall(".//testcase")
        require(len(cases) == 1 and cases[0].get("name") == "test_actual_disposable_joint_restore_readback"
                and all(cases[0].find(key) is None for key in ("failure", "error", "skipped")))
    finally:
        for role in reversed(moved):
            require((folder / role).resolve(strict=True) == folder / role and not (work / role).exists())
            (folder / role).rename(work / role)


def restored_application(work, images, network, target, backend, dataset, business, dates, receipt):
    # The independent SQL readback has finished with all writers stopped.
    # Only now start the clone's Java authority and the real Agent lifespan.
    from deployment_assets import sql
    folder = work / "restored"
    current = inspect("network", network)
    require(current["Internal"] and set(current["Containers"]) == {target["Id"]})
    key, = [value.partition("=")[2] for value in backend["Config"]["Env"]
            if value.startswith("INTERNAL_SERVICE_KEY=")]
    require(len(key) >= 32)
    uid = int(docker("run", "--rm", "--network=none", "--pull=never", "--user", "appuser",
                     "--entrypoint", "id", images["agent"], "-u"))
    require(uid > 0)
    mounts = []
    for name, dest in (("agent-runtime", "/app/runtime"), ("chroma", "/app/data/chroma")):
        directory = folder / name
        marker = directory / ".dataset-id"
        require(marker.resolve(strict=True) == marker and marker.read_text().strip() == dataset)
        if uid != os.getuid():
            run("setfacl", "-m", f"u:{uid}:r--", marker)
            run("setfacl", "-m", f"u:{uid}:" + ("rwx" if name == "agent-runtime" else "r-x"), directory)
            lock = directory / "agent-instance.lock"
            if name == "agent-runtime" and lock.exists():
                require(lock.resolve(strict=True) == lock and lock.is_file())
                run("setfacl", "-m", f"u:{uid}:rw-", lock)
        mounts.extend(["--mount", f"type=bind,source={directory},target={dest}" + (",readonly" if name == "chroma" else "")])
    runtime = folder / "agent-roles/agent-restored-runtime.dsn"
    require(runtime.resolve(strict=True) == runtime and runtime.is_file())
    mounts.extend(["--mount", f"type=bind,source={runtime},target=/run/secrets/agent_runtime_dsn,readonly"])
    common = ["docker", "run", "--rm", "--network", network, "--pull=never", "--log-driver=none",
              "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,size=96m",
              "-e", "APP_ENV=validation", "-e", "VALIDATION_ALLOW_FIXTURES=yes", "-e", "LOG_DIR=/tmp/logs",
              "-e", "AMAP_API_KEY=fixture", "-e", "LLM_API_KEY=fixture", "-e", "LLM_BASE_URL=http://127.0.0.1:1"]
    query = "SELECT count(*) FROM outbound_reservations WHERE kind='embedding'"
    before = int(sql(target["Id"], "trip_restore", query))
    docker("start", backend["Id"])
    try:
        mock = run(*common, "-d", "--network-alias", "amap-fixture", "-e", "VALIDATION_AMAP_ONLY=yes",
                   "-e", "VALIDATION_JOINT_PG=yes",
                   "--mount", f"type=bind,src={SCRIPTS / 'fixtures'},dst=/app/scripts/fixtures,readonly",
                   images["agent"], "python", "-B",
                   "scripts/fixtures/validation_server.py").decode().strip()
        require(re.fullmatch("[a-f0-9]{64}", mock))
        try:
            require(inspect("container", mock)["Image"] == images["agent"])
            receipt["stage"] = "restored_agent_lifespan"
            settings = dict(INTERNAL_SERVICE_KEY=key, OUTBOUND_LEDGER_REQUIRED="true",
                            BUSINESS_URL="http://" + backend["Name"][1:] + ":9000",
                            DATASET_ID=dataset, DATASET_ENROLL_NEW="false", DATA_DIR="/app/runtime",
                            CHROMA_DIR="/app/data/chroma", AGENT_DB_HOST=target["Name"][1:],
                            AGENT_DB_DSN_FILE="/run/secrets/agent_runtime_dsn", RAG_ENABLED="true",
                            EMBEDDING_BASE_URL="http://amap-fixture:9000/v1", EMBEDDING_MODEL="synthetic-3072",
                            EMBEDDING_API_KEY="fixture", EMBEDDING_DIMENSIONS="3072")
            script = Path(__file__).with_name("joint_restored_agent.py").read_text(encoding="utf-8")
            result = subprocess.run([*common, "-i", *mounts, *(arg for name in settings for arg in ("-e", name)),
                                     images["agent"], "python", "-B", "-c", script],
                                    env={**os.environ, **settings}, capture_output=True, check=True, timeout=150,
                                    input=json.dumps({"business": business, "dates": dates}).encode())
            require(result.stdout.splitlines()[-1:] == [b"joint-application-readback-ok"])
            require(int(sql(target["Id"], "trip_restore", query)) == before + 2)
            receipt.update(restored_agent_application_verified=True, restored_embedding_reservations=2)
        finally:
            docker("stop", "-t", "10", mock)
    finally:
        docker("stop", "-t", "30", backend["Id"])


def execute(parent, work, revision, receipt):
    sys.path[:0] = [str(SCRIPTS), str(BACKEND)]
    from deployment_assets import services, sql
    from backup_java_deployment import backup
    from restore_java_backup import restore

    images = verify_images(revision)
    nonce = secrets.token_hex(6)
    dataset = "synthetic-trip-joint-" + nonce
    project = "trip-joint-src-" + nonce
    network = project + "_default"
    for command, resource in (("ps", "container"), ("network", "network"), ("volume", "volume")):
        args = ["ps", "-aq"] if resource == "container" else [command, "ls", "-q"]
        require(not docker(*args, "--filter", "label=com.docker.compose.project=" + project).strip())
    receipt["stage"] = "disposable_source"
    compose = prepare(work, project, dataset, images)
    receipt["stage"] = "start_source_java"
    compose("up", "-d", "--no-build", "--pull", "never", "--wait", "postgres", "backend")
    receipt["stage"] = "verify_source_database"
    pg = inspect("container", project + "-postgres-1")
    require(pg["Image"] == images["postgres"] and inspect("network", network)["Internal"]
            and not pg["HostConfig"]["PortBindings"] and pg["Mounts"][0]["Name"] == project + "_migration_database")
    require(sql(pg["Id"], "trip", "SELECT dataset_id FROM deployment_identity WHERE id=1") == dataset)
    require(sql(pg["Id"], "trip", "SELECT count(*) FROM trip_records") == "0")
    receipt["stage"] = "authorized_storage_setup"
    compose("run", "--no-deps", "--rm", "-T", "setup")
    # Frontend metadata belongs in the supported four-service backup. No published port is required.
    receipt["stage"] = "start_source_agent"
    compose("up", "-d", "--no-build", "--pull", "never", "--wait", "agent", "frontend")
    receipt["stage"] = "verify_live_images"
    actual = services(project)
    require({name: row["Image"] for name, row in actual.items()} == images)
    receipt["stage"] = "synthetic_accounts"
    business, dates = populate(actual["agent"]["Id"], pg["Id"], receipt)
    receipt["stage"] = "stop_all_source_writers"
    compose("stop", "-t", "30", "frontend", "backend", "agent", "amap-fixture")
    source = peer(pg["Id"], {k: actual[k]["Id"] for k in ("backend", "agent")}, network, images["postgres"])
    require(verify_images(revision) == images)
    receipt["stage"] = "shared_backup"
    with contextlib.redirect_stdout(None):
        manifest = backup(work / "backup", project=project, private_config_dir=work / "private")
    require(manifest["schema"] == "Java/Flyway-AgentPG-v3" and manifest["images"] == images)
    receipt["stage"] = "verify_upload_archive"
    doc = business["document"]
    doc["upload_member"] = document_member(work / "backup/knowledge_uploads.tar", doc["upload_sha256"])
    receipt["stage"] = "isolated_restore"
    with contextlib.redirect_stdout(None):
        restored = restore(work / "backup", work / "restored", postgres_image=images["postgres"])
    network = restored["network"]
    require(re.fullmatch("trip-final-restore-[a-f0-9]{12}", network))
    suffix = network.rsplit("-", 1)[1]
    backend = inspect("container", "trip-final-restore-backend-" + suffix)
    target = inspect("container", "trip-final-restore-pg-" + suffix)
    require(backend["Config"]["Labels"]["codex.task"] == "trip-planner-final"
            and backend["Image"] == images["backend"] and set(backend["NetworkSettings"]["Networks"]) == {network}
            and backend["Name"][1:] in restored["containers"] and target["Name"][1:] in restored["containers"])
    docker("stop", "-t", "30", backend["Id"])
    dest = peer(target["Id"], {"backend": backend["Id"]}, network, images["postgres"])
    receipt["stage"] = "actual_joint_readback"
    readback(parent, work, dict(schema="trip-joint-restore-integration-fixture/v1", source_commit=revision,
             run_id=os.environ["GITHUB_RUN_ID"], source_nonce=nonce, target_nonce=suffix,
             dataset_id=dataset, postgres_image_id=images["postgres"], source=source, target=dest, business=business), receipt)
    uploads, = [item for item in backend["Mounts"] if item["Destination"] == "/data/uploads"]
    require(Path(uploads["Source"]) == (work / "restored/knowledge_uploads").resolve(strict=True)
            and uploads["RW"] is False and (work / "restored/restore-report.json").is_file())
    receipt["stage"] = "restored_application_setup"
    restored_application(work, images, network, target, backend, dataset, business, dates, receipt)
    require(receipt["restored_agent_application_verified"] and verify_images(revision) == images)
    receipt.update(stage="passed", passed=True, source_revision=revision, images=images,
                   agent_tables=13, actual_readback_tests=1, owners=2, retained=2, deleted=1, documents=1)


def main():
    receipt = dict(stage="guard", passed=False, synthetic_only=True, actual_model_calls=0,
                   restored_agent_application_verified=False, promotion_allowed=False)
    try:
        import agent_pg_storage_fixture as standard
        revision = standard.guard()
        require(os.environ["GITHUB_ACTOR"] == os.environ["GITHUB_TRIGGERING_ACTOR"] == "WangJinyangX"
                and os.environ["GITHUB_RUN_ATTEMPT"] == "1" and sys.platform == "linux"
                and not any(key.startswith("AGENT_DB_JOINT_TEST_") for key in os.environ))
        parent = Path(os.environ["RUNNER_TEMP"])
        require(parent.is_absolute() and parent.resolve(strict=True) == parent and parent.is_dir())
        inputs = ["tools/operations", "backend/scripts", "backend/app", "deploy/compose/validation", "backend/" + READBACK]
        require(not run("git", "status", "--porcelain", "--untracked-files=all", "--", *inputs))
        import shutil
        require(shutil.which("setfacl"))
        os.umask(0o077)
        # The hosted runner and its internal-only networks are disposable. Never export the private workspace.
        work = Path(tempfile.mkdtemp(prefix="trip-joint-private-", dir=parent))
        execute(parent, work, revision, receipt)
    except Exception as exc:
        receipt["failure"] = type(exc).__name__ if type(exc).__name__ in {
            "RuntimeError", "ValueError", "KeyError", "FileNotFoundError", "PermissionError", "TimeoutError",
            "TimeoutExpired", "CalledProcessError", "RestoreVerificationFailure", "AssertionError"} else "other"
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
