"""Independent legacy-finalization contract in a third synthetic PostgreSQL DB.

The actual PostgreSQL case is opt-in. The fixture owner provisions and retires
the explicitly disposable third database; this test starts no service, creates
no database/role, discovers no .env, imports no user data and calls no Java,
model or provider. No test resets or reuses a previously populated fixture.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace

import pytest

from app.storage.contracts import canonical_json
from app.storage.database import DatabaseSettings, PostgresDatabase, schema_sha256, verify_enrollment_receipt
from app.storage.legacy_archive import write_private_bundle
from app.storage.legacy_import import LegacyImporter
from scripts import finalize_legacy_storage as finalize
from scripts import migrate_agent_ledgers as ledger_command
from scripts.import_legacy_index import authority_identity
from test_legacy_import_integration import _source as index_source, _runtime_pending
from test_ledger_migration_integration import _synthetic_source as ledger_source


_PREFIX = "AGENT_DB_FINALIZE_TEST_"
_FIELDS = (
    "DISPOSABLE", "HOST", "PORT", "NAME", "DATASET_ID", "MIGRATOR_ROLE",
    "RUNTIME_ROLE", "OWNER_ROLE", "MIGRATOR_DSN_FILE", "RUNTIME_DSN_FILE",
    "OWNER_DSN_FILE", "PGVECTOR_VERSION",
)
_KEYS = tuple(_PREFIX + key for key in _FIELDS)


def _settings(env):
    if not any(env.get(key) for key in _KEYS):
        return None
    if not all(env.get(key) for key in _KEYS):
        raise ValueError("All explicit finalization fixture parameters are required")
    values = {key: env[_PREFIX + key] for key in _FIELDS}
    match = re.fullmatch(r"trip_agent_import_test_([a-z0-9][a-z0-9_]{0,31})", values["NAME"])
    if values["DISPOSABLE"] != "1" or match is None:
        raise ValueError("Explicit third disposable synthetic legacy DB identity required")
    nonce = match.group(1)
    if (values["DATASET_ID"], values["MIGRATOR_ROLE"], values["RUNTIME_ROLE"]) != (
        "synthetic-trip-agent-import-test:" + nonce,
        "trip_agent_migrator_test_" + nonce,
        "trip_agent_runtime_test_" + nonce,
    ):
        raise ValueError("All dedicated legacy fixture identities must use the same nonce")
    if values["OWNER_ROLE"] != "postgres" or values["HOST"] not in {"127.0.0.1", "::1"}:
        raise ValueError("Explicit synthetic loopback fixture and provisioned owner required")
    if values["PGVECTOR_VERSION"] != "1.0.0":
        raise ValueError("Expected provisioned pgvector 1.0.0")
    if values["NAME"] in {env.get("AGENT_DB_TEST_NAME"), env.get("AGENT_DB_IMPORT_TEST_NAME")}:
        raise ValueError("Finalization must not operate on a prior integration fixture")
    if values["DATASET_ID"] in {env.get("AGENT_DB_TEST_DATASET_ID"), env.get("AGENT_DB_IMPORT_TEST_DATASET_ID")}:
        raise ValueError("Finalization must not reuse a prior fixture dataset")
    paths = [Path(values[key]) for key in ("MIGRATOR_DSN_FILE", "RUNTIME_DSN_FILE", "OWNER_DSN_FILE")]
    if len({str(path.resolve(strict=False)) for path in paths}) != 3 or any(
        not path.is_absolute() or path.name.lower().startswith(".env") for path in paths
    ):
        raise ValueError("Three distinct explicit fixture secrets required; never .env")
    for path in paths:
        if str(path.resolve(strict=False)) in {
            str(Path(env[key]).resolve(strict=False))
            for key in ("AGENT_DB_TEST_DSN_FILE", "AGENT_DB_IMPORT_TEST_MIGRATOR_DSN_FILE",
                        "AGENT_DB_IMPORT_TEST_RUNTIME_DSN_FILE") if env.get(key)
        }:
            raise ValueError("Finalization must not use a prior fixture credential file")
    port = int(values["PORT"])
    migration = DatabaseSettings(
        paths[0], values["DATASET_ID"], values["HOST"], port, values["NAME"],
        values["MIGRATOR_ROLE"], statement_timeout_ms=60000, purpose="migration",
    )
    runtime = DatabaseSettings(
        paths[1], values["DATASET_ID"], values["HOST"], port, values["NAME"],
        values["RUNTIME_ROLE"], statement_timeout_ms=60000, purpose="runtime",
    )
    owner = SimpleNamespace(
        dataset_id=values["DATASET_ID"], host=values["HOST"], port=port,
        database=values["NAME"], owner_role=values["OWNER_ROLE"], owner_dsn_file=paths[2],
        fixture=True, confirm_isolated_write_free_window=True,
    )
    return migration, runtime, owner


def test_finalization_fixture_guard_is_independent_and_never_opens_dsn():
    assert _settings({}) is None
    unused = Path(__file__).resolve().parent
    good = dict(zip(_KEYS, ("1", "127.0.0.1", "19583", "trip_agent_import_test_final3",
        "synthetic-trip-agent-import-test:final3", "trip_agent_migrator_test_final3",
        "trip_agent_runtime_test_final3", "postgres", str(unused / "unused-migrator.dsn"),
        str(unused / "unused-runtime.dsn"), str(unused / "unused-owner.dsn"), "1.0.0")))
    migration, runtime, owner = _settings(good)
    assert migration.purpose == "migration" and runtime.purpose == "runtime"
    assert migration.dataset_id == runtime.dataset_id == owner.dataset_id
    assert owner.fixture and owner.owner_role == "postgres"
    for changed in (
        {"HOST": "example.invalid"}, {"NAME": "trip_agent"}, {"DISPOSABLE": "0"},
        {"DATASET_ID": "synthetic-trip-agent-import-test:other"},
        {"MIGRATOR_ROLE": "trip_agent_migrator_test_other"},
        {"OWNER_ROLE": "trip_agent_runtime_test_final3"}, {"PGVECTOR_VERSION": "0.8.1"},
        {"OWNER_DSN_FILE": str(unused / ".env")}, {"OWNER_DSN_FILE": str(unused / "unused-runtime.dsn")},
        {"PORT": "0"},
    ):
        with pytest.raises(ValueError):
            _settings({**good, **{_PREFIX + key: value for key, value in changed.items()}})
    for old in (
        {"AGENT_DB_IMPORT_TEST_NAME": owner.database},
        {"AGENT_DB_TEST_DATASET_ID": owner.dataset_id},
        {"AGENT_DB_IMPORT_TEST_RUNTIME_DSN_FILE": str(owner.owner_dsn_file)},
    ):
        with pytest.raises(ValueError):
            _settings({**good, **old})
    with pytest.raises(ValueError):
        _settings({_PREFIX + "OWNER_DSN_FILE": str(unused / "unused-owner.dsn")})


def _prepare_sources(root, dataset):
    # These are wholly invented export fixtures from the previous independent
    # tests. Give the index manifest the actual digest of a synthetic Java
    # snapshot, then archive it using the real private bundle writer.
    private = root / ".local"
    private.mkdir()
    java = {"revision": "synthetic-finalize-revision",
            "documents": [{"id": 5, "version": 3}, {"id": 6, "version": 2}],
            "records": [{"user_id": 7, "id": 42, "version": 2}, {"user_id": 8, "id": 42, "version": 3}]}
    authority = authority_identity(dataset, java)
    index, original_versions = index_source(dataset)
    assert authority["authority_versions"] == original_versions
    index = replace(index, java_revision=authority["java_revision"],
                    java_fingerprint=authority["java_fingerprint"],
                    authority_versions_sha256=authority["authority_versions_sha256"])
    bundle = private / "index-bundle"
    bundle_sha = write_private_bundle(bundle, index)
    accounting_root = private / "ledger-source"
    accounting_root.mkdir()
    accounting, _ = ledger_source(accounting_root, dataset)
    plan = accounting_root / "migration-plan.json"
    args = SimpleNamespace(
        mode="inspect", dataset_id=dataset, bundle=bundle, bundle_sha256=bundle_sha,
        ledger_root=accounting_root, ledger_plan=plan, ledger_plan_sha256=accounting.plan_sha256,
        receipt=private / "receipt.json", reviewed_receipt_sha256=None,
        confirm_isolated_write_free_window=True,
    )
    # Actual parser of both isolated files; no mocks for source readback.
    read_index, read_accounting = finalize.source_snapshots(args)
    assert read_index.manifest() == index.manifest()
    assert read_accounting.source_manifest == accounting.source_manifest
    return args, read_index, read_accounting, authority


def _source_hashes(args):
    paths = [path for folder in (args.bundle, args.ledger_root)
             for path in folder.iterdir() if path.is_file()]
    return {str(path.relative_to(args.bundle.parent)): sha256(path.read_bytes()).hexdigest()
            for path in paths}


def _example_receipt(args, index, accounting, authority):
    # Pure schema fixture, not a real owner inspection or approval.
    source_sha = sha256(index.manifest()).hexdigest()
    ledger_sha = sha256(canonical_json(accounting.source_manifest)).hexdigest()
    budget = accounting.source_manifest["budget"]["normalized_counts_sha256"]
    evaluation = accounting.source_manifest["evaluation"]["records_sha256"]
    return {
        "format": 1, "purpose": "trip-agent-legacy-storage-final-reconciliation-v1",
        "dataset_id": args.dataset_id, "import_id": index.import_id,
        "source_manifest_sha256": source_sha, "source_bundle_sha256": args.bundle_sha256,
        "source_tree_sha256": index.source_tree_sha256, "ledger_plan_sha256": args.ledger_plan_sha256,
        "ledger_manifest_sha256": ledger_sha, "schema_sha256": schema_sha256(),
        "postgres": "17.12", "pgvector": "1.0.0", "mutation_revision": 1,
        "java_revision": authority["java_revision"], "java_fingerprint": authority["java_fingerprint"],
        "authority_versions_sha256": authority["authority_versions_sha256"],
        "index": {"manifest_sha256": source_sha, "collections": 6,
                  "rows": sum(item.source_count for item in index.generations),
                  "scoped_history": 6, "commands": 5, "erasure_marks": 2,
                  "exact_pg_binary_and_typed_scopes": True, "ordered_and_unordered_manifests": True},
        "ledgers": {"manifest_sha256": ledger_sha, "budget_counter_count": 4,
                    "budget_counts_sha256": budget, "evaluation_record_count": 4,
                    "evaluation_records_sha256": evaluation, "exact_source_counts_rates_and_ordered_usage": True},
        "independent_review_required": True, "source_only_read": True, "no_model_requests": True,
    }


def test_actual_private_source_roundtrip_and_canonical_receipt_contract_without_pg(monkeypatch):
    with tempfile.TemporaryDirectory(prefix="trip-finalize-source-fixture-") as location:
        args, index, accounting, authority = _prepare_sources(Path(location), "synthetic-trip-agent-import-test:local3")
        before = _source_hashes(args)
        assert not args.receipt.exists()
        data = _example_receipt(args, index, accounting, authority)
        raw = canonical_json(data)
        receipt_sha = sha256(raw).hexdigest()
        assert verify_enrollment_receipt(raw, receipt_sha, data["source_manifest_sha256"], args.dataset_id, index.import_id)
        assert not verify_enrollment_receipt(raw, "0" * 64, data["source_manifest_sha256"], args.dataset_id, index.import_id)
        assert not verify_enrollment_receipt(raw, receipt_sha, "0" * 64, args.dataset_id, index.import_id)
        assert not verify_enrollment_receipt(raw, receipt_sha, data["source_manifest_sha256"], "other-dataset", index.import_id)
        assert not verify_enrollment_receipt(raw, receipt_sha, data["source_manifest_sha256"], args.dataset_id, "other-import")
        for patch in (
            {"format": True}, {"dataset_id": "other-dataset"}, {"import_id": "other-import"}, {"no_model_requests": False},
            {"extra_field": "synthetic-unapproved-field"}, {"schema_sha256": "0" * 64},
            {"index": {**data["index"], "scoped_history": data["index"]["rows"] + 1}},
            {"ledgers": {**data["ledgers"], "budget_counter_count": 3}},
            {"ledgers": {**data["ledgers"], "evaluation_records_sha256": None}},
        ):
            changed = canonical_json({**data, **patch})
            assert not verify_enrollment_receipt(changed, sha256(changed).hexdigest(),
                                                data["source_manifest_sha256"], args.dataset_id, index.import_id)
        noncanonical = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        assert not verify_enrollment_receipt(noncanonical, sha256(noncanonical).hexdigest(),
                                            data["source_manifest_sha256"], args.dataset_id, index.import_id)
        monkeypatch.setattr(finalize, "owner_transaction", lambda *_: pytest.fail("Invalid request must not open owner connection"))
        denied = SimpleNamespace(**{**vars(args), "confirm_isolated_write_free_window": False})
        with pytest.raises(ValueError, match="write-free"):
            finalize.run(denied)
        args.receipt.write_bytes(raw)
        bad = SimpleNamespace(**{**vars(args), "mode": "activate", "reviewed_receipt_sha256": "0" * 64})
        with pytest.raises(ValueError, match="Reviewed receipt bytes differ"):
            finalize.run(bad)
        assert args.receipt.read_bytes() == raw
        with pytest.raises(ValueError, match="new private receipt only"):
            finalize.run(args)
        assert _source_hashes(args) == before


def test_cli_distinguishes_committed_activation_and_postcommit_java_drift(monkeypatch, capsys):
    # Pure CLI result routing test. No activation is asserted; this synthetic
    # return shape describes what the real PostgreSQL case will independently check.
    with tempfile.TemporaryDirectory(prefix="trip-finalize-cli-fixture-") as location:
        root = Path(location)
        invoked = []
        def synthetic_result(args):
            invoked.append(args.mode)
            return {"activation_committed": True, "ready_for_start": False,
                    "review_receipt_sha256": "a" * 64}
        monkeypatch.setattr(finalize, "run", synthetic_result)
        argv = [
            "--mode", "activate", "--owner-dsn-file", str(root / "unused.dsn"),
            "--bundle", str(root / "unused-bundle"), "--ledger-root", str(root / "unused-ledgers"),
            "--ledger-plan", str(root / "unused-plan"), "--receipt", str(root / "unused-receipt"),
            "--bundle-sha256", "b" * 64, "--ledger-plan-sha256", "c" * 64,
            "--dataset-id", "synthetic", "--database", "trip_agent_import_test_cli",
            "--owner-role", "postgres", "--host", "127.0.0.1", "--port", "19583",
            "--reviewed-receipt-sha256", "a" * 64, "--fixture", "--confirm-isolated-write-free-window",
        ]
        assert finalize.main(argv) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out)["activation_committed"] is True
        assert json.loads(captured.out)["ready_for_start"] is False
        assert not captured.err and invoked == ["activate"]


# Each query is fixed and private to the separately named synthetic fixture.
# xmin is a readback aid proving exact replay did not rewrite existing rows.
_STATE_QUERIES = {
    "dataset": "SELECT dataset_id,enrollment_state,mutation_revision,source_manifest_sha256,xmin::text AS tx FROM agent_storage.dataset",
    "imports": "SELECT import_id,manifest_sha256,state,xmin::text AS tx FROM agent_storage.legacy_import ORDER BY import_id",
    "receipts": "SELECT import_id,source_manifest_sha256,receipt_sha256,xmin::text AS tx FROM agent_storage.legacy_migration_receipt ORDER BY import_id",
    "generations": "SELECT family,generation_id,state,manifest_sha256,xmin::text AS tx FROM agent_storage.index_generation ORDER BY family,generation_id",
    "chunks": "SELECT family,generation_id,vector_id,ordinal,embedding_fp32_sha256,history_user_id,history_record_id,xmin::text AS tx FROM agent_storage.index_chunk ORDER BY family,generation_id,ordinal",
    "active": "SELECT family,generation_id,xmin::text AS tx FROM agent_storage.active_index ORDER BY family",
    "commands": "SELECT identity,version,complete,xmin::text AS tx FROM agent_storage.index_command ORDER BY identity",
    "erasures": "SELECT identity,version,reason,xmin::text AS tx FROM agent_storage.index_erasure ORDER BY identity",
    "budget": "SELECT campaign_id,limits,xmin::text AS tx FROM agent_storage.budget_campaign ORDER BY campaign_id",
    "counters": "SELECT campaign_id,kind,used,call_limit,xmin::text AS tx FROM agent_storage.budget_counter ORDER BY campaign_id,kind",
    "evaluation": "SELECT campaign_id,rate_card_sha256,cost_limit_nano,xmin::text AS tx FROM agent_storage.eval_campaign ORDER BY campaign_id",
    "usage": "SELECT campaign_id,ordinal,request_id,reserved_nano,estimated_nano,status,xmin::text AS tx FROM agent_storage.eval_request ORDER BY campaign_id,ordinal",
}


def _state(args):
    with finalize.owner_transaction(args, False) as conn:
        return {key: conn.execute(sql).fetchall() for key, sql in _STATE_QUERIES.items()}


class SyntheticRollback(RuntimeError):
    pass


def _assert_reconcile_denial(args, index, accounting, authority, statement, params, expected):
    before = _state(args)
    # Test-only mutation inside an explicitly disposable owner transaction;
    # force rollback even when the expected ordinary integrity refusal occurs.
    with pytest.raises(SyntheticRollback):
        with finalize.owner_transaction(args, True) as conn:
            conn.execute(statement, params)
            with pytest.raises(ValueError, match=expected):
                finalize.reconcile(conn, index, accounting, authority, args, True)
            raise SyntheticRollback("controlled synthetic test rollback")
    assert _state(args) == before


def test_real_pg_finalizer_read_only_review_atomic_activation_and_exact_retry(monkeypatch):
    configured = _settings(os.environ)
    if configured is None:
        pytest.skip("Explicit separate AGENT_DB_FINALIZE_TEST_* fixture not supplied")
    migration, runtime, owner = configured
    migration_db, runtime_db = PostgresDatabase(migration), PostgresDatabase(runtime)
    baseline = _state(owner)
    assert len(baseline["dataset"]) == 1
    assert baseline["dataset"][0]["dataset_id"] == owner.dataset_id
    assert baseline["dataset"][0]["enrollment_state"] == "legacy_pending"
    assert baseline["dataset"][0]["mutation_revision"] == 0
    assert baseline["dataset"][0]["source_manifest_sha256"] is None
    assert all(not rows for name, rows in baseline.items() if name != "dataset")
    _runtime_pending(runtime_db)
    with finalize.owner_transaction(owner, False) as connection:
        assert connection.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "repeatable read"
        assert connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
    with finalize.owner_transaction(owner, True) as connection:
        assert connection.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] == "serializable"
        assert connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "off"

    with tempfile.TemporaryDirectory(prefix="trip-finalize-pg-fixture-") as location:
        source_args, index, accounting, authority = _prepare_sources(Path(location), owner.dataset_id)
        args = SimpleNamespace(**{**vars(owner), **vars(source_args)})
        hashes = _source_hashes(args)
        assert LegacyImporter(migration_db).import_snapshot(
            index, java_revisions=authority["authority_versions"],
            confirmed_java_revision=authority["java_revision"], confirmed_java_fingerprint=authority["java_fingerprint"],
        ) is True
        assert ledger_command.migrate(migration_db, accounting)["inserted"] is True
        committed_import = _state(args)
        assert committed_import["dataset"][0]["mutation_revision"] == 1
        assert committed_import["dataset"][0]["enrollment_state"] == "legacy_pending"
        assert tuple(len(committed_import[k]) for k in ("generations", "active", "commands", "erasures", "budget", "counters", "evaluation", "usage")) == (6, 2, 5, 2, 1, 4, 1, 4)
        assert len(committed_import["chunks"]) == sum(g.source_count for g in index.generations)
        assert not committed_import["receipts"]
        _runtime_pending(runtime_db)

        # Independent ordinary-data integrity negatives; all are rolled back.
        variants = (
            ("UPDATE agent_storage.index_chunk SET history_user_id=NULL,history_record_id=NULL WHERE family=%s AND generation_id=%s AND vector_id=%s",
             ("trip_history", "old-active", "h7"), "typed history scope"),
            ("UPDATE agent_storage.index_generation SET embedding_identity=jsonb_set(embedding_identity,'{dimensions}','3072.0'::jsonb) WHERE family=%s AND generation_id=%s",
             ("trip_knowledge", "old-active"), "generation metadata|embedding identity"),
            ("UPDATE agent_storage.index_chunk SET content=%s WHERE family=%s AND generation_id=%s AND vector_id=%s",
             ("synthetic changed content", "trip_knowledge", "old-active", "doc-z"), "contents or order"),
            ("UPDATE agent_storage.active_index SET generation_id=%s WHERE family=%s",
             ("old-retained", "trip_knowledge"), "active generation pair"),
            ("UPDATE agent_storage.index_command SET complete=NOT complete WHERE identity=%s",
             ("history:7:42",), "command ledger"),
            ("UPDATE agent_storage.index_erasure SET reason=%s WHERE identity=%s",
             ("versioned_command", "document:999"), "erasure marks"),
            ("UPDATE agent_storage.budget_counter SET used=used+1 WHERE campaign_id=%s AND kind=%s",
             (accounting.budget_campaign, "text"), "Budget target"),
            ("UPDATE agent_storage.eval_request SET reserved_nano=reserved_nano+1 WHERE campaign_id=%s AND ordinal=%s",
             (accounting.eval_campaign, 3), "Evaluation target"),
        )
        for statement, params, pattern in variants:
            _assert_reconcile_denial(args, index, accounting, authority, statement, params, pattern)
        assert _state(args) == committed_import

        # The real source parser must read the same frozen bytes twice.
        first_source = finalize.source_snapshots
        calls = []
        old_plan = args.ledger_plan.read_bytes()
        def change_plan_after_first_read(receive_args):
            parsed = first_source(receive_args)
            calls.append(True)
            if len(calls) == 1:
                args.ledger_plan.write_bytes(old_plan + b" ")
            return parsed
        with monkeypatch.context() as patch:
            patch.setattr(finalize, "current_authority", lambda dataset: deepcopy(authority))
            patch.setattr(finalize, "source_snapshots", change_plan_after_first_read)
            try:
                with pytest.raises(ValueError):
                    finalize.run(args)
            finally:
                args.ledger_plan.write_bytes(old_plan)
        assert calls == [True] and not args.receipt.exists()
        assert _source_hashes(args) == hashes and _state(args) == committed_import

        drift = {**authority, "java_revision": "synthetic-java-revision-drift"}
        with monkeypatch.context() as patch:
            readings = iter((authority, drift))
            patch.setattr(finalize, "current_authority", lambda dataset: deepcopy(next(readings)))
            with pytest.raises(ValueError, match="Source or Java authority changed"):
                finalize.run(args)
        assert not args.receipt.exists() and _state(args) == committed_import

        monkeypatch.setattr(finalize, "current_authority", lambda dataset: deepcopy(authority))
        inspected = finalize.run(args)
        assert inspected["isolated_target_verified"] and inspected["independent_review_required"]
        assert not inspected["activation_committed"] and not inspected["ready_for_start"]
        raw = args.receipt.read_bytes()
        approved_sha = sha256(raw).hexdigest()
        expected = _example_receipt(args, index, accounting, authority)
        # Validate against the independent synthetic receipt contract; exact
        # scoped history count is independently derived from original rows.
        expected["index"]["scoped_history"] = sum(
            doc.history_scope is not None for item in index.generations for doc in item.documents
        )
        assert raw == canonical_json(expected)
        assert inspected["review_receipt_sha256"] == approved_sha
        assert verify_enrollment_receipt(raw, approved_sha, expected["source_manifest_sha256"], args.dataset_id, index.import_id)
        assert _state(args) == committed_import
        with pytest.raises(ValueError, match="new private receipt only"):
            finalize.run(args)
        assert args.receipt.read_bytes() == raw

        # A syntactically valid review file and matching SHA are not sufficient
        # when the recomputed actual PostgreSQL/Java/source receipt differs.
        forged_path = args.receipt.parent / "different-review.json"
        altered = canonical_json({**expected, "index": {**expected["index"], "rows": expected["index"]["rows"] + 1}})
        forged_path.write_bytes(altered)
        forged = SimpleNamespace(**{**vars(args), "mode": "activate", "receipt": forged_path,
                                   "reviewed_receipt_sha256": sha256(altered).hexdigest()})
        with pytest.raises(ValueError, match="Current independent reconciliation differs"):
            finalize.run(forged)
        assert _state(args) == committed_import

        activate = SimpleNamespace(**{**vars(args), "mode": "activate", "reviewed_receipt_sha256": approved_sha})
        original_owner_transaction = finalize.owner_transaction
        reached = []
        class FailAfterReceipt:
            def __init__(self, connection):
                self.connection = connection

            def execute(self, sql, *params, **options):
                if "UPDATE agent_storage.dataset SET enrollment_state='legacy_verified'" in sql:
                    assert self.connection.execute("SELECT count(*) AS n FROM agent_storage.legacy_migration_receipt").fetchone()["n"] == 1
                    assert self.connection.execute("SELECT enrollment_state FROM agent_storage.dataset WHERE singleton").fetchone()["enrollment_state"] == "legacy_pending"
                    reached.append(True)
                    raise SyntheticRollback("controlled interruption after actual receipt INSERT")
                return self.connection.execute(sql, *params, **options)

        @contextmanager
        def interrupted_owner(receive_args, activate_mode):
            with original_owner_transaction(receive_args, activate_mode) as connection:
                yield FailAfterReceipt(connection)

        with monkeypatch.context() as patch:
            patch.setattr(finalize, "owner_transaction", interrupted_owner)
            with pytest.raises(SyntheticRollback):
                finalize.run(activate)
        assert reached == [True]
        assert _state(args) == committed_import
        _runtime_pending(runtime_db)

        # Cross-database drift observed only after PostgreSQL commitment is
        # not rollback. The explicit result must prohibit runtime launch.
        with monkeypatch.context() as patch:
            readings = iter((authority, authority, drift))
            patch.setattr(finalize, "current_authority", lambda dataset: deepcopy(next(readings)))
            result = finalize.run(activate)
        assert result["activation_committed"] and not result["ready_for_start"]
        assert not result["exact_already_activated"]
        committed = _state(args)
        assert committed["dataset"][0]["enrollment_state"] == "legacy_verified"
        assert committed["dataset"][0]["source_manifest_sha256"] == expected["source_manifest_sha256"]
        assert committed["dataset"][0]["mutation_revision"] == 1
        assert len(committed["receipts"]) == 1 and committed["receipts"][0]["receipt_sha256"] == approved_sha
        for key in committed_import:
            if key not in {"dataset", "receipts"}:
                assert committed[key] == committed_import[key]

        # With stable synthetic Java authority, exact retry is a no-op.
        retry = finalize.run(activate)
        assert retry["activation_committed"] and retry["ready_for_start"] and retry["exact_already_activated"]
        assert retry["review_receipt_sha256"] == approved_sha
        assert _state(args) == committed  # includes actual xmin for every relevant row
        # Only after the explicit stable retry does this isolated runtime
        # role perform an ordinary read via the real application gate.
        with runtime_db.transaction(read_only=True) as connection:
            marker = connection.execute("SELECT enrollment_state,source_manifest_sha256 FROM agent_storage.dataset WHERE singleton").fetchone()
            assert marker == {"enrollment_state": "legacy_verified", "source_manifest_sha256": expected["source_manifest_sha256"]}
            assert connection.execute("SELECT count(*) AS n FROM agent_storage.active_index").fetchone()["n"] == 2
        assert args.receipt.read_bytes() == raw and _source_hashes(args) == hashes
