import io
import json
import os
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import backup_database as client
import deployment_assets as assets


def backend(url="jdbc:postgresql://db.example.test:5433/actual?sslmode=verify-full&sslrootcert=/run/certs/ca.pem"):
    return {"Id":"backend", "Config":{"Env":["JDBC_DATABASE_URL="+url,"POSTGRES_USER=actual_user","POSTGRES_PASSWORD=private-fixture", "JWT_SECRET_KEY=never-project", "LLM_API_KEY=never-project"]},
            "Mounts":[{"Destination":"/run/certs","RW":False}], "NetworkSettings":{"Networks":{"owned-backend":{}}}}


def test_actual_jdbc_overrides_an_unrelated_local_database():
    decoy={"Name":"/decoy", "Config":{"Env":["POSTGRES_DB=wrong","POSTGRES_USER=wrong"]}, "NetworkSettings":{"Networks":{"owned-backend":{"Aliases":["postgres"]}}}}
    selected=client.target(backend(), decoy)
    assert (selected["host"],selected["port"],selected["database"],selected["user"],selected["local"])==("db.example.test",5433,"actual","actual_user",False)
    local=client.target(backend("jdbc:postgresql://postgres/localdb"),decoy)
    assert local["local"] and local["database"]=="localdb" and local["user"]=="actual_user"


@pytest.mark.parametrize("url", [
    "jdbc:postgresql:actual", "jdbc:postgresql://db1,db2/actual?sslmode=verify-full",
    "jdbc:postgresql://user:secret@db/actual", "jdbc:postgresql://db/actual#fragment",
    "jdbc:postgresql://db/actual?sslmode=require", "jdbc:postgresql://db/actual?sslmode=verify-ca",
    "jdbc:postgresql://db/actual?sslmode=verify-full&sslrootcert=/cert&user=wrong",
    "jdbc:postgresql://db/actual?sslmode=verify-full&sslrootcert=/cert&sslmode=disable",
    "jdbc:postgresql://db/actual?sslmode=verify-full&sslrootcert=/cert&options=-csearch_path=other",
    "jdbc:postgresql://db/actual?sslmode=verify-full&sslrootcert=/cert&sslcert=/client",
    "jdbc:postgresql://db/actual?sslmode=verify-full&sslrootcert=/cert&connectTimeout=0",
    "jdbc:postgresql://db:0/actual", "jdbc:postgresql://db/actual%2Fother",
    "jdbc:postgresql://db/actual?sslmode=verify-full&sslrootcert=%ZZ",
    "jdbc:postgresql://127.0.0.1/actual?sslmode=verify-full&sslrootcert=/cert",
])
def test_ambiguous_or_unmapped_jdbc_fails_before_any_docker_operation(url):
    with pytest.raises(ValueError):client.target(backend(url))


def test_tls_file_requires_actual_read_only_mount_and_refuses_symlinks(monkeypatch):
    source=backend()
    source["Mounts"][0]["RW"]=True
    with pytest.raises(ValueError,match="read-only"):client.mounted_certificate(source,"/run/certs/ca.pem")
    source["Mounts"][0]["RW"]=False
    content=io.BytesIO()
    with tarfile.open(fileobj=content,mode="w") as archive:
        row=tarfile.TarInfo("ca.pem");row.type=tarfile.SYMTYPE;row.linkname="/elsewhere";archive.addfile(row)
    monkeypatch.setattr(client,"docker",lambda *args:content.getvalue())
    with pytest.raises(ValueError,match="regular"):client.mounted_certificate(source,"/run/certs/ca.pem")


@pytest.mark.parametrize("version", [170012, 180001])
def test_client_projects_only_database_settings_and_stops(tmp_path, monkeypatch, version):
    calls = []
    def docker(*args, data=None, env=None):
        calls.append((args, data, env))
        return b"client-container"
    monkeypatch.setattr(client, "docker", docker)
    monkeypatch.setattr(client, "mounted_certificate", lambda *_: b"public certificate")
    monkeypatch.setattr(client, "sql", lambda *_: json.dumps({
        "database":"actual", "user":"actual_user", "version":version, "ssl":True}))
    monkeypatch.setattr(client, "inspect", lambda _: {"Image":"client-image"})
    monkeypatch.setenv("PGHOST", "unrelated")
    monkeypatch.setenv("PGPASSWORD", "not-for-client")
    source = backend()
    source["Config"]["Env"][2] = r"POSTGRES_PASSWORD=private:fixture\with spaces"
    backup = client.DatabaseClient({"backend":source}, tmp_path/"private")
    if version == 180001:
        with pytest.raises(ValueError, match="PostgreSQL17"):
            with backup:
                pytest.fail("wrong server accepted")
    else:
        with backup:
            assert backup.image == "client-image"
    assert calls[-1][0] == ("stop", "client-container")
    run, stdin, env = calls[0]
    assert stdin is None and "--network" in run and "owned-backend" in run
    assert "--publish" not in run and "--rm" not in run and "--env-file" not in run
    names = {run[i+1] for i, arg in enumerate(run) if arg == "--env"}
    assert names == {"PGHOST","PGPORT","PGDATABASE","PGUSER","PGPASSFILE","PGSSLMODE","PGSSLROOTCERT",
                     "PGCONNECT_TIMEOUT","PGAPPNAME","PGOPTIONS","PGGSSENCMODE"}
    assert (env["PGHOST"],env["PGDATABASE"],env["PGUSER"]) == ("db.example.test","actual","actual_user")
    assert os.environ["PGHOST"] == "unrelated"
    assert env["PGPASSFILE"] == "/var/lib/postgresql/data/pgpass"
    assert any(str(v).startswith("/var/lib/postgresql/data:") and "mode=0700" in v for v in run)
    command, payload, _ = calls[1]
    assert command[:3] == ("exec", "-i", "client-container")
    assert payload == b"db.example.test:5433:actual:actual_user:private\\:fixture\\\\with spaces\n"
    assert all("private:fixture" not in str(args) for args, _, _ in calls)
    assert not (tmp_path/"private/postgres-client.env").exists()
    assert not any(b"private:fixture" in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())
    if os.name != "nt":
        assert (tmp_path/"private").stat().st_mode & 0o777 == 0o700


def test_verified_local_pair_only_projects_the_two_databases(tmp_path, monkeypatch):
    writes = []
    def docker(*args, data=None, env=None):
        if data is not None:
            writes.append(data)
        return b"client-container"
    monkeypatch.setattr(client, "docker", docker)
    monkeypatch.setattr(client, "sql", lambda *_: json.dumps({
        "database":"trip_java", "user":"actual_user", "version":170012, "ssl":False}))
    monkeypatch.setattr(client, "inspect", lambda _: {"Image":"client-image"})
    source = backend("jdbc:postgresql://postgres/trip_java")
    deployed = {"backend":source,"postgres":{"Name":"/postgres"}}
    backup = client.DatabaseClient(deployed, tmp_path/"private")
    backup.include_agent = True
    with backup:
        assert writes == [b"postgres:5432:trip_java:actual_user:private-fixture\n"
                          b"postgres:5432:trip_agent:actual_user:private-fixture\n"]


def test_optional_postgres_does_not_change_default_service_contract(monkeypatch):
    records={name:{"Id":name,"Config":{"Labels":{"com.docker.compose.service":name,"com.docker.compose.oneoff":"False","com.docker.compose.project.config_files":"fixture.yml"}}} for name in ("backend","agent","frontend")}
    monkeypatch.setattr(assets,"docker",lambda *args:" ".join(records).encode())
    monkeypatch.setattr(assets,"inspect",lambda key:records[key])
    with pytest.raises(RuntimeError,match="four"):assets.services("fixture")
    assert set(assets.services("fixture",require_postgres=False))==set(records)


@pytest.mark.parametrize("key,value",[("SPRING_DATASOURCE_URL","jdbc:postgresql://other/wrong"),("SPRING_DATASOURCE_PASSWORD","other"),("SPRING_APPLICATION_JSON",'{}'),("SPRING_CONFIG_ADDITIONAL_LOCATION","/extra.yml"),("JAVA_TOOL_OPTIONS","-Dspring.datasource.url=jdbc:postgresql://other/wrong"),("JAVA_OPTS","--spring.config.location=/other.yml")])
def test_spring_or_launch_target_overrides_are_explicitly_rejected(key,value):
    source=backend();source["Config"]["Env"].append(key+"="+value)
    with pytest.raises(ValueError,match="overrides"):client.target(source)


def test_direct_java_arguments_rejected_but_ordinary_jvm_tls_options_preserved():
    source=backend();source["Config"]["Env"].append("JAVA_TOOL_OPTIONS=-Djavax.net.ssl.trustStore=/run/certs/trust.jks")
    assert client.target(source)["database"]=="actual"
    source["Config"]["Cmd"]=["--spring.datasource.username=other"]
    with pytest.raises(ValueError,match="overrides"):client.target(source)


def test_container_specific_dns_target_override_is_not_silently_ignored():
    source=backend();source["HostConfig"]={"ExtraHosts":["db.example.test:10.0.0.9"]}
    with pytest.raises(ValueError,match="DNS/host"):client.target(source)
