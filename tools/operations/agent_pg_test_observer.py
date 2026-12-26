"""Fixed small ordinary SQL/test-failure categories for disposable fixture runs."""
import ast
import json
import os
from pathlib import Path
import re
import pytest

ALLOWED_TYPES={"AssertionError","StorageUnavailable","StaleGeneration","IndexStateError","LedgerConflict","LedgerExhausted",
 "OperationalError","ProgrammingError","DataError","IntegrityError","InternalError","InterfaceError","NotSupportedError",
 "ValueError","TypeError","KeyError","AttributeError","RuntimeError","ModuleNotFoundError","ImportError","UndefinedFunction",
 "UndefinedTable","InsufficientPrivilege","InvalidParameterValue","InvalidSchemaName","CheckViolation","ForeignKeyViolation",
 "UniqueViolation","SyntaxError","DuplicateObject","InvalidPassword","InvalidAuthorizationSpecification","ConnectionFailure"}
_EVENTS=[]
def classify_exception(error):
    name=type(error).__name__
    state=getattr(error,"sqlstate",None)
    if name=="StorageUnavailable":
        match=re.fullmatch(r"Agent PostgreSQL transaction failed [(]([A-Z0-9]{5})[)]",str(error))
        if match:
            state=match.group(1)
    if not isinstance(state,str) or re.fullmatch(r"[A-Z0-9]{5}",state) is None:
        state=None
    return {"type":name if name in ALLOWED_TYPES else "unclassified","sqlstate":state}


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item,call):
    outcome=yield
    report=outcome.get_result()
    if not report.failed or call.excinfo is None or call.when not in {"setup","call","teardown"}:
        return
    p=Path(str(item.path))
    if p.parent.name!="storage" or p.name not in {"test_postgres_integration.py",
        "test_legacy_import_integration.py","test_ledger_migration_integration.py","test_finalize_legacy_integration.py","test_postgres_rag_runtime.py"}:
        return
    name=(item.originalname or item.name).split("[",1)[0]
    allowed={node.name for node in ast.walk(ast.parse(p.read_bytes())) if isinstance(node,ast.FunctionDef) and node.name.startswith("test_")}
    if name not in allowed:
        return
    record={"test":name,"stage":call.when,**classify_exception(call.excinfo.value)}
    if record not in _EVENTS:
        _EVENTS.append(record)


def pytest_sessionfinish(session,exitstatus):
    path=Path(os.environ["TRIP_PG_TEST_OBSERVER_RECEIPT"])
    if not path.is_absolute() or path.is_symlink() or path.exists() or len(_EVENTS)>30:
        raise RuntimeError("Expected one ordinary private synthetic receipt")
    with path.open("x",encoding="utf-8") as file:
        json.dump(_EVENTS,file,sort_keys=True)
