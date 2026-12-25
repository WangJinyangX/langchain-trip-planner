"""New deployments must not inherit old Docker credentials or acceptance mode."""
import importlib.util
import os
from pathlib import Path

import pytest
from dotenv import dotenv_values

spec = importlib.util.spec_from_file_location(
    "prepare_deployment", Path(__file__).resolve().parents[2] / "scripts/prepare_java_deployment.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_new_config_is_normal_mode_and_private(tmp_path, monkeypatch):
    sources = []
    def source(path):
        sources.append(path.name)
        return {"JWT_SECRET_KEY": "", "LLM_API_KEY": "fixture-model-key"}
    monkeypatch.setattr(module, "dotenv_values", source)
    output = tmp_path / "runtime"
    module.prepare(output)
    business = dotenv_values(output / "business.env")
    agent = dotenv_values(output / "agent.env")
    assert sources == [".env"]
    assert len(business["JWT_SECRET_KEY"]) >= 32
    assert business["WORKERS_ENABLED"] == "true"
    assert agent["ACCEPTANCE_BUDGET_CAMPAIGN"] == ""
    assert agent["TRIP_EVAL_USAGE_CAMPAIGN"] == ""
    assert "ACCEPTANCE_BUDGET_FILE" not in agent
    assert agent["AGENT_DB_DSN_FILE"] == "/run/secrets/agent_runtime_dsn"
    assert agent["INTERNAL_SERVICE_KEY"] == business["INTERNAL_SERVICE_KEY"]
    assert agent["DATASET_ID"] == business["DATASET_ID"]
    assert agent["DATA_DIR"] == "/app/runtime"
    assert agent["CHROMA_DIR"] == "/app/data/chroma"
    if os.name != "nt":
        assert output.stat().st_mode & 0o777 == 0o700
        assert all(path.stat().st_mode & 0o777 == 0o600 for path in output.glob("*.env"))
    assert business["DATASET_ENROLL_NEW"] == "true"
    assert business["ACCESS_TOKEN_EXPIRE_MINUTES"] == "120"
    assert not any(key in agent for key in ("JWT_SECRET_KEY", "POSTGRES_PASSWORD", "DATABASE_URL", "JDBC_DATABASE_URL"))
    before = (output / "business.env").read_bytes()
    with pytest.raises(FileExistsError):
        module.prepare(output)
    assert (output / "business.env").read_bytes() == before
    from psycopg.conninfo import conninfo_to_dict
    rt=conninfo_to_dict((output/"agent-db-runtime.dsn").read_text().strip())
    mg=conninfo_to_dict((output/"agent-db-migration.dsn").read_text().strip())
    admin=conninfo_to_dict((output/"agent-db-admin.dsn").read_text().strip())
    assert rt["dbname"]==mg["dbname"]=="trip_agent" and admin["dbname"]=="postgres"
    assert rt["user"]=="trip_agent_runtime" and mg["user"]=="trip_agent_migrator"
    assert len({rt["password"],mg["password"],admin["password"]})==3
    assert all(secret not in (output/"agent.env").read_text() for secret in (rt["password"],mg["password"],admin["password"]))
    assert dotenv_values(output/"agent-db-provision.env")["AGENT_DB_INIT_MODE"]=="fresh"


@pytest.mark.parametrize("config", [{"JWT_SECRET_KEY": "weak"}, {"LLM_API_KEY": "bad'quote"}])
def test_invalid_config_writes_nothing(tmp_path, monkeypatch, config):
    monkeypatch.setattr(module, "dotenv_values", lambda _: config)
    output = tmp_path / "runtime"
    with pytest.raises((RuntimeError, ValueError)):
        module.prepare(output)
    assert not output.exists()


def test_upgrade_preserves_credentials_and_adds_split_amap_keys(tmp_path, monkeypatch):
    output = tmp_path / "runtime"
    output.mkdir()
    (output / "postgres.env").write_text("POSTGRES_PASSWORD='existing-db'\nPOSTGRES_USER='trip'\n", encoding="utf-8")
    (output / "business.env").write_text(
        "JWT_SECRET_KEY='existing-jwt-secret-with-more-than-32-bytes'\n"
        "INTERNAL_SERVICE_KEY='existing-internal'\nJDBC_DATABASE_URL='jdbc:existing'\nDATASET_ID='synthetic-enrolled'\n", encoding="utf-8")
    (output / "agent.env").write_text(
        "INTERNAL_SERVICE_KEY='existing-internal'\nLLM_API_KEY='existing-model'\nDATASET_ID='synthetic-enrolled'\nBUSINESS_URL='http://backend:9000'\n", encoding="utf-8")
    monkeypatch.setattr(module, "dotenv_values", lambda path: (
        {"AMAP_REST_API_KEY": "rest-key", "AMAP_MCP_API_KEY": "mcp-key"}
        if path.name == ".env" else dotenv_values(path)))
    module.upgrade(output)

    business = dotenv_values(output / "business.env")
    agent = dotenv_values(output / "agent.env")
    assert business["JWT_SECRET_KEY"] == "existing-jwt-secret-with-more-than-32-bytes"
    assert business["JDBC_DATABASE_URL"] == "jdbc:existing"
    assert business["AMAP_REST_API_KEY"] == "rest-key"
    assert agent["INTERNAL_SERVICE_KEY"] == "existing-internal"
    assert agent["LLM_API_KEY"] == "existing-model"
    assert agent["AMAP_API_KEY"] == "mcp-key"
    assert dotenv_values(output/"agent-db-provision.env")["AGENT_DB_INIT_MODE"]=="legacy"
    previous={name:(output/name).read_bytes() for name in module.AGENT_STORAGE_FILES}
    module.upgrade(output)
    assert {name:(output/name).read_bytes() for name in module.AGENT_STORAGE_FILES}==previous

    assert business["ACCESS_TOKEN_EXPIRE_MINUTES"] == "120"
    import base64
    assert len(base64.b64decode(business["ACCOUNT_SECURITY_ENCRYPTION_KEY"])) == 32
    if os.name != "nt":
        assert output.stat().st_mode & 0o777 == 0o700
        assert all((output/name).stat().st_mode & 0o777 == 0o600 for name in ("postgres.env","business.env","agent.env"))
    assert not any(key in agent for key in ("JWT_SECRET_KEY", "POSTGRES_PASSWORD", "DATABASE_URL", "JDBC_DATABASE_URL"))


@pytest.mark.parametrize("key", ["LLM_API_KEY", "OPENAI_API_KEY", "VISION_API_KEY", "EMBEDDING_API_KEY"])
def test_upgrade_rejects_accidental_key_removal_before_writing(tmp_path, monkeypatch, key):
    monkeypatch.setattr(module, "ROOT", tmp_path)
    source = tmp_path / "backend" / ".env"
    source.parent.mkdir()
    source.write_text(f"{key}=original\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    module.prepare(runtime)
    before = {p.name: p.read_bytes() for p in runtime.iterdir()}

    source.write_text(f"{key}=\nAMAP_REST_API_KEY=changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        module.upgrade(runtime)
    assert {p.name: p.read_bytes() for p in runtime.iterdir()} == before

    source.write_text(f"{key}=rotated\n", encoding="utf-8")
    module.upgrade(runtime)
    assert dotenv_values(runtime / "agent.env")[key] == "rotated"

def test_partial_storage_secret_cannot_reset(tmp_path,monkeypatch):
    monkeypatch.setattr(module,"dotenv_values",lambda _: {"LLM_API_KEY":"synthetic"})
    output=tmp_path/"runtime"
    module.prepare(output)
    business=dotenv_values(output/"business.env");agent=dotenv_values(output/"agent.env");postgres=dotenv_values(output/"postgres.env")
    # Missing one file must not silently generate new credentials for the rest.
    (output/"agent-db-migration.dsn").unlink()
    preserved=(output/"agent-db-runtime.dsn").read_bytes()
    with pytest.raises(RuntimeError,match="Partial Agent"):
        module._storage_files(output,postgres,business,agent,"fresh")
    assert (output/"agent-db-runtime.dsn").read_bytes()==preserved
