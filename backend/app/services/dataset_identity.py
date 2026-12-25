"""A derived index is rebuildable, but switching datasets must still be explicit."""
import os
import time
from pathlib import Path
import httpx

def verify_marker(folder: Path, identity: str, initialize: bool) -> None:
    marker = folder / ".dataset-id"
    if folder.is_symlink() or marker.is_symlink():
        raise RuntimeError("Dataset markers cannot be symlinks")
    if marker.exists():
        if marker.read_text(encoding="utf-8").strip() != identity:
            raise RuntimeError("Persistent mount belongs to another dataset")
        return
    folder.mkdir(parents=True, exist_ok=True)
    if not initialize or any(folder.iterdir()):
        raise RuntimeError("Persistent mount has no verified dataset marker")
    with marker.open("x", encoding="utf-8") as stream:
        stream.write(identity + "\n")


def _read_business_dataset(client,base,key,wait_seconds=60):
    """Wait only for ordinary startup availability, never retry identity errors."""
    deadline=time.monotonic()+wait_seconds
    while True:
        try:
            response=client.get(base.rstrip("/")+"/internal/v2/dataset",headers={"X-Service-Key":key})
        except (httpx.ConnectError,httpx.TimeoutException):
            pass
        else:
            if response.status_code not in (502,503,504):
                response.raise_for_status()
                value=response.json()
                if not isinstance(value,dict):
                    raise RuntimeError("Business dataset response has invalid shape")
                return value
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise RuntimeError("Business dataset service did not become ready")
        time.sleep(min(1.0,remaining))


def verify_dataset(runtime: Path) -> None:
    identity = os.environ.get("DATASET_ID", "")
    if not identity:
        if os.environ.get("APP_ENV") == "production":
            raise RuntimeError("Production requires DATASET_ID")
        return
    # Docker Desktop can start existing group members concurrently. Wait only
    # for normal Java startup/network readiness; a wrong dataset, rejected
    # credentials, malformed response or existing marker still fails closed.
    with httpx.Client(timeout=5, follow_redirects=False) as client:
        expected=_read_business_dataset(client,os.environ["BUSINESS_URL"],os.environ["INTERNAL_SERVICE_KEY"])
    if expected.get("dataset_id") != identity:
        raise RuntimeError("Business and Agent DATASET_ID differ")
    allow = expected.get("allow_initialize") is True and os.environ.get("DATASET_ENROLL_NEW") == "true"
    verify_marker(runtime, identity, allow)
    verify_marker(Path(os.environ["CHROMA_DIR"]), identity, allow)
    # Strengthen the existing mount and Java authority checks; do not remove
    # either legacy marker or initialize a missing old dataset during migration.
    # The separate PostgreSQL runtime connection verifies database, role,
    # dataset marker, exact schema source and explicit enrollment receipt.
    from ..storage.database import DatabaseSettings, PostgresDatabase
    database = PostgresDatabase(DatabaseSettings.from_env())
    with database.transaction(read_only=True):
        pass
