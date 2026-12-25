"""Dedicated Agent database connection boundary.

The business PostgreSQL database remains Java-owned. Only a secret-file DSN
for a separate Agent database and its limited runtime role is accepted here.
No schema creation or automatic enrollment occurs on an application connection.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Protocol


_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_SUPPORTED_SCHEMA = 1


class StorageUnavailable(RuntimeError):
    """A safe operational error; never contains a credential or an SQL statement."""


@dataclass(frozen=True, slots=True)
class DatabaseSettings:
    dsn_file: Path
    dataset_id: str
    host: str
    port: int
    database: str
    role: str
    connect_timeout: int = 5
    statement_timeout_ms: int = 5000
    purpose: str = "runtime"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DatabaseSettings:
        env = os.environ if env is None else env
        if env.get("AGENT_DB_DSN"):
            raise StorageUnavailable("Configure Agent database credentials through AGENT_DB_DSN_FILE")
        try:
            return cls(
                dsn_file=Path(env["AGENT_DB_DSN_FILE"]),
                dataset_id=env["DATASET_ID"],
                host=env.get("AGENT_DB_HOST", "postgres"),
                port=int(env.get("AGENT_DB_PORT", "5432")),
                database=env.get("AGENT_DB_NAME", "trip_agent"),
                role=env.get("AGENT_DB_ROLE", "trip_agent_runtime"),
                connect_timeout=int(env.get("AGENT_DB_CONNECT_TIMEOUT", "5")),
                statement_timeout_ms=int(env.get("AGENT_DB_STATEMENT_TIMEOUT_MS", "5000")),
            )
        except (KeyError, TypeError, ValueError):
            raise StorageUnavailable("Dedicated Agent database settings are missing or invalid") from None

    def __post_init__(self) -> None:
        if not isinstance(self.dsn_file, Path) or not self.dsn_file.is_absolute():
            raise ValueError("Agent database secret file must be absolute")
        if not isinstance(self.dataset_id, str) or not self.dataset_id or chr(0) in self.dataset_id:
            raise ValueError("Dataset identity is required")
        if (
            not isinstance(self.host, str) or not self.host or "," in self.host or "/" in self.host
            or any(character.isspace() for character in self.host)
        ):
            raise ValueError("Expected one explicitly configured database host")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Invalid Agent database port")
        if not isinstance(self.database,str) or not _NAME.fullmatch(self.database) or not self.database.startswith("trip_agent"):
            raise ValueError("Expected a dedicated Agent database name")
        if self.purpose not in {"runtime","migration"}:
            raise ValueError("Unexpected Agent database purpose")
        expected_role = "trip_agent_runtime" if self.purpose == "runtime" else "trip_agent_migrator"
        if not isinstance(self.role,str) or not _NAME.fullmatch(self.role) or not self.role.startswith(expected_role):
            raise ValueError("Expected a dedicated least-privilege Agent role for the explicit purpose")
        if type(self.connect_timeout) is not int or not 1 <= self.connect_timeout <= 30:
            raise ValueError("Invalid Agent database connection timeout")
        if type(self.statement_timeout_ms) is not int or not 100 <= self.statement_timeout_ms <= 60000:
            raise ValueError("Invalid Agent database statement timeout")

    def read_dsn(self) -> str:
        try:
            if self.dsn_file.is_symlink() or not self.dsn_file.is_file() or self.dsn_file.stat().st_size > 16384:
                raise ValueError()
            value = self.dsn_file.read_text(encoding="utf-8").strip()
            if not value or chr(0) in value or len(value.splitlines()) != 1:
                raise ValueError()
            return value
        except (OSError, UnicodeError, ValueError):
            raise StorageUnavailable("Agent database secret file is unavailable or invalid") from None


class TransactionDatabase(Protocol):
    def transaction(self, *, read_only: bool = False, timeout_ms: int | None = None): ...
    def jsonb(self, value: Any) -> Any: ...
    def vector(self, values: tuple[float, ...]) -> Any: ...


def validate_conninfo(settings: DatabaseSettings, parameters: Mapping[str, str]) -> None:
    """Check parsed DSN against the separately configured target before connecting."""
    supported = {"host", "port", "dbname", "user", "password", "sslmode"}
    if set(parameters) - supported:
        raise StorageUnavailable("Unexpected Agent database connection option")
    try:
        port = int(parameters.get("port", "5432"))
    except ValueError:
        raise StorageUnavailable("Unexpected Agent database port") from None
    if (
        parameters.get("host") != settings.host
        or port != settings.port
        or parameters.get("dbname") != settings.database
        or parameters.get("user") != settings.role
        or not parameters.get("password")
    ):
        raise StorageUnavailable("Agent database credentials do not match the dedicated target")


def reject_ambient_connection_options(env: Mapping[str,str] | None = None) -> None:
    env=os.environ if env is None else env
    if any(env.get(name) for name in (
        "PGSERVICE","PGSERVICEFILE","PGHOSTADDR","PGOPTIONS","PGPASSFILE",
        "PGSSLCERT","PGSSLKEY","PGSSLROOTCERT","PGSSLCRL","PGSSLCRLDIR",
        "PGSSLMODE","PGREQUIRESSL","PGTARGETSESSIONATTRS","PGCHANNELBINDING","PGGSSENCMODE",
    )):
        raise StorageUnavailable("Ambient PostgreSQL connection configuration is not supported")


def schema_sha256() -> str:
    path=Path(__file__).resolve().parent/"migrations"/"001_agent_storage.sql"
    return hashlib.sha256(path.read_bytes()).hexdigest()


_FINAL_RECEIPT_FIELDS = {
    "format","purpose","dataset_id","import_id","source_manifest_sha256","source_bundle_sha256",
    "source_tree_sha256","ledger_plan_sha256","ledger_manifest_sha256","schema_sha256","postgres",
    "pgvector","mutation_revision","java_revision","java_fingerprint","authority_versions_sha256",
    "index","ledgers","independent_review_required","source_only_read","no_model_requests",
}


def verify_enrollment_receipt(raw: bytes, expected_sha: str, source_sha: str, dataset_id: str, import_id: str) -> bool:
    from .contracts import canonical_json
    try:
        if type(raw) is not bytes or not 0<len(raw)<=65536 or hashlib.sha256(raw).hexdigest()!=expected_sha:
            return False
        value=json.loads(raw)
        if not isinstance(value,dict) or set(value)!=_FINAL_RECEIPT_FIELDS or canonical_json(value)!=raw:
            return False
        digests=("source_manifest_sha256","source_bundle_sha256","source_tree_sha256","ledger_plan_sha256",
                 "ledger_manifest_sha256","schema_sha256","java_fingerprint","authority_versions_sha256")
        if any(not isinstance(value[key],str) or re.fullmatch(r"[a-f0-9]{64}",value[key]) is None for key in digests):
            return False
        if (
            type(value["format"]) is not int or value["format"]!=1 or
            value["purpose"]!="trip-agent-legacy-storage-final-reconciliation-v1" or value["dataset_id"]!=dataset_id or
            value["source_manifest_sha256"]!=source_sha or value["schema_sha256"]!=schema_sha256() or
            value["postgres"]!="17.12" or value["pgvector"]!="1.0.0" or type(value["mutation_revision"]) is not int or
            value["mutation_revision"]!=1 or value["import_id"]!=import_id or not isinstance(import_id,str) or not import_id or
            not isinstance(value["java_revision"],str) or not value["java_revision"] or
            any(value[k] is not True for k in ("independent_review_required","source_only_read","no_model_requests"))
        ):
            return False
        index=value["index"]; ledgers=value["ledgers"]
        if not isinstance(index,dict) or set(index)!={"manifest_sha256","collections","rows","scoped_history",
               "commands","erasure_marks","exact_pg_binary_and_typed_scopes","ordered_and_unordered_manifests"}:
            return False
        if not isinstance(ledgers,dict) or set(ledgers)!={"manifest_sha256","budget_counter_count",
               "budget_counts_sha256","evaluation_record_count","evaluation_records_sha256",
               "exact_source_counts_rates_and_ordered_usage"}:
            return False
        if index["manifest_sha256"]!=source_sha or ledgers["manifest_sha256"]!=value["ledger_manifest_sha256"] or \
           index["exact_pg_binary_and_typed_scopes"] is not True or index["ordered_and_unordered_manifests"] is not True or \
           ledgers["exact_source_counts_rates_and_ordered_usage"] is not True:
            return False
        for key in ("collections","rows","scoped_history","commands","erasure_marks"):
            if type(index[key]) is not int or index[key]<0:
                return False
        if index["collections"]<2 or index["scoped_history"]>index["rows"] or index["erasure_marks"]>index["commands"]:
            return False
        for count,digest_key in (("budget_counter_count","budget_counts_sha256"),("evaluation_record_count","evaluation_records_sha256")):
            if type(ledgers[count]) is not int or ledgers[count]<0:
                return False
            d=ledgers[digest_key]
            if d is not None and (not isinstance(d,str) or re.fullmatch(r"[a-f0-9]{64}",d) is None):
                return False
            if ledgers[count]>0 and d is None:
                return False
        if ledgers["budget_counter_count"] not in {0,4} or (ledgers["budget_counter_count"]==0)!=(ledgers["budget_counts_sha256"] is None):
            return False
        return True
    except (TypeError,KeyError,ValueError,UnicodeError):
        return False


class PostgresDatabase:
    def __init__(self, settings: DatabaseSettings):
        self.settings = settings

    @staticmethod
    def _driver():
        try:
            import psycopg
            from psycopg.conninfo import conninfo_to_dict
            from psycopg.rows import dict_row
            from psycopg.types.json import Jsonb
            from pgvector import Vector
            from pgvector.psycopg import register_vector
        except ImportError:
            raise StorageUnavailable("Configured PostgreSQL vector storage drivers are not installed") from None
        return psycopg, conninfo_to_dict, dict_row, Jsonb, Vector, register_vector

    def jsonb(self, value: Any) -> Any:
        _, _, _, Jsonb, _, _ = self._driver()
        return Jsonb(value)

    def vector(self, values: tuple[float, ...]) -> Any:
        _, _, _, _, Vector, _ = self._driver()
        # The locked pgvector 0.5.x codec accepts list or ndarray, not the
        # immutable FP32 tuple used by the repository. Preserve every value.
        return Vector(list(values))

    def _assert_identity(self, connection) -> None:
        row = connection.execute(
            """SELECT current_database() AS database_name,current_user AS role_name,
            current_setting('server_version_num')::integer AS server_version,
            (SELECT extversion FROM pg_catalog.pg_extension WHERE extname='vector') AS vector_version"""
        ).fetchone()
        if not row or row["database_name"] != self.settings.database or row["role_name"] != self.settings.role:
            raise StorageUnavailable("Connected database or role differs from the Agent configuration")
        if (type(row["server_version"]) is not int or row["server_version"]//10000!=17
            or row["vector_version"]!="1.0.0"):
            raise StorageUnavailable("Unsupported PostgreSQL major or vector extension version")
        # Require the actual dataset marker installed by the explicit migration role.
        # The application is not allowed to invent an empty dataset on connection.
        marker = connection.execute(
            """SELECT dataset_id,schema_version,enrollment_state,source_manifest_sha256
            FROM agent_storage.dataset WHERE singleton"""
        ).fetchone()
        if not marker or marker["dataset_id"] != self.settings.dataset_id or marker["schema_version"] != _SUPPORTED_SCHEMA:
            raise StorageUnavailable("Agent database dataset identity or migration version differs")
        migration=connection.execute(
            "SELECT source_sha256 FROM agent_storage.schema_migration WHERE version=%s",
            (_SUPPORTED_SCHEMA,),
        ).fetchone()
        if not migration or migration["source_sha256"]!=schema_sha256():
            raise StorageUnavailable("Agent database schema source identity differs")
        state=marker["enrollment_state"]
        if state not in {"fresh_ready","legacy_pending","legacy_verified"}:
            raise StorageUnavailable("Agent database enrollment state is unknown")
        if state=="legacy_pending" and self.settings.purpose!="migration":
            raise StorageUnavailable("Legacy Agent storage migration is not independently verified")
        if state=="legacy_verified":
            receipt=connection.execute(
                """SELECT r.import_id,r.receipt_sha256,r.receipt_canonical,i.manifest_sha256 AS source_manifest_sha256
                FROM agent_storage.legacy_migration_receipt r JOIN agent_storage.legacy_import i USING(import_id)
                WHERE r.source_manifest_sha256=%s AND i.state='activated'""",
                (marker["source_manifest_sha256"],),
            ).fetchall()
            if (len(receipt)!=1 or receipt[0]["source_manifest_sha256"]!=marker["source_manifest_sha256"]
                or not verify_enrollment_receipt(bytes(receipt[0]["receipt_canonical"]),receipt[0]["receipt_sha256"],
                                                 marker["source_manifest_sha256"],self.settings.dataset_id,receipt[0]["import_id"])):
                raise StorageUnavailable("Legacy Agent storage migration receipt differs")

    @contextmanager
    def transaction(self, *, read_only: bool = False, timeout_ms: int | None = None) -> Iterator[Any]:
        psycopg, parse, dict_row, _, _, register_vector = self._driver()
        dsn = self.settings.read_dsn()
        try:
            parameters = parse(dsn)
        except (ValueError, psycopg.Error):
            raise StorageUnavailable("Agent database secret is not a valid connection string") from None
        validate_conninfo(self.settings, parameters)
        reject_ambient_connection_options()
        limit = self.settings.statement_timeout_ms
        if timeout_ms is not None:
            if type(timeout_ms) is not int or timeout_ms < 1:
                raise ValueError("Invalid operation timeout")
            limit = min(limit, timeout_ms)
        try:
            with psycopg.connect(
                dsn, row_factory=dict_row, connect_timeout=self.settings.connect_timeout,
                application_name="trip-agent-storage",
            ) as connection:
                # These are fixed known SQL settings, not interpolated user options.
                if read_only:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                connection.execute("SELECT set_config('statement_timeout', %s, true)", (str(limit),))
                connection.execute("SET LOCAL search_path TO pg_catalog, agent_storage, public")
                self._assert_identity(connection)
                register_vector(connection)
                yield connection
        except psycopg.Error as exc:
            # sqlalchemy/psycopg error details may contain input values or a DSN.
            # Preserve only the bounded standard SQLSTATE for operational classification.
            state = getattr(exc, "sqlstate", None)
            suffix = f" ({state})" if isinstance(state, str) and re.fullmatch(r"[A-Z0-9]{5}", state) else ""
            raise StorageUnavailable("Agent PostgreSQL transaction failed" + suffix) from None
