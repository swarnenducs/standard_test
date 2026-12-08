"""Execute generated SQL against the Microsoft Fabric SQL endpoint (read-only).

Connection logic follows Fabric-Flow-Platform (src/tools/fabric_sql.py):
an Entra ID access token (az login locally, managed identity on Azure) is passed
to pyodbc with ODBC Driver 18 (or 17) for SQL Server.

Safety: only a single SELECT (CTEs allowed) is executed. Anything that could
change data (INSERT/UPDATE/DELETE/MERGE, DDL, SELECT INTO, EXEC) is refused
before connecting. Rows returned are capped at FABRIC_MAX_ROWS.
"""

from __future__ import annotations

import decimal
import logging
import re
import struct
import time
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from app.config import Settings, get_settings

log = logging.getLogger(__name__)
# azure-identity logs every failed credential in the chain at WARNING; keep the app log readable.
logging.getLogger("azure.identity").setLevel(logging.ERROR)

TOKEN_SCOPE = "https://database.windows.net/.default"
SQL_COPT_SS_ACCESS_TOKEN = 1256
_TRANSIENT_MARKERS = (
    "hyt00", "hyt01", "08s01", "08001", "40197", "40501", "40613",
    "timeout", "timed out", "communication link failure", "tcp provider",
    "connection was forcibly closed", "service is currently busy",
)


@dataclass
class ExecutionResult:
    ok: bool
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    truncated: bool = False
    elapsed_s: float = 0.0
    error: str | None = None
    dry_run: bool = False


# ------------------------------------------------------------------- guard
def check_read_only(sql: str) -> str | None:
    """Return a reason the SQL must not be executed, or None if it is a single read-only SELECT."""
    if not sql or not sql.strip():
        return "No SQL to execute."
    try:
        statements = [s for s in sqlglot.parse(sql, read="tsql") if s is not None]
    except Exception as exc:
        return f"SQL does not parse as T-SQL: {str(exc).splitlines()[0]}"
    if len(statements) != 1:
        return f"Exactly one statement is allowed (found {len(statements)})."
    stmt = statements[0]
    if not isinstance(stmt, exp.Query):
        return f"Only SELECT queries are executed (found {type(stmt).__name__.upper()})."
    if stmt.find(exp.Into):
        return "SELECT ... INTO is not allowed (it creates a table)."
    blocked = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter, exp.Command)
    for node_type in blocked:
        if stmt.find(node_type):
            return f"{node_type.__name__.upper()} is not allowed."
    return None


# --------------------------------------------------------------- connection
def _driver_major(name: str) -> int:
    m = re.search(r"ODBC\s+Driver\s+(\d+)\s+for\s+SQL\s+Server", name, flags=re.IGNORECASE)
    return int(m.group(1)) if m else -1


def resolve_driver(configured: str, available: list[str]) -> str:
    """Pick the configured driver, else the newest 'ODBC Driver NN for SQL Server' installed."""
    if configured in available and _driver_major(configured) >= 0:
        return configured
    modern = [d for d in available if _driver_major(d) >= 0]
    if not modern:
        raise RuntimeError(
            "ODBC Driver 18 (or 17) for SQL Server is not installed. Run startup.ps1 (Windows) or "
            f"startup.sh (Linux) to install it. Installed drivers: {available!r}"
        )
    return max(modern, key=_driver_major)


def _token_struct(token: str) -> bytes:
    raw = token.encode("utf-16-le")
    return struct.pack("<I", len(raw)) + raw


def _connect(s: Settings):
    import pyodbc
    from azure.identity import AzureCliCredential, ChainedTokenCredential, DefaultAzureCredential

    if not s.fabric_odbc_dsn and not (s.fabric_sql_server and s.fabric_sql_database):
        raise RuntimeError("Set FABRIC_SQL_SERVER and FABRIC_SQL_DATABASE (or FABRIC_ODBC_DSN) to execute SQL.")
    # Check the driver first: it is the first thing to fix on a new machine.
    driver = resolve_driver(s.fabric_odbc_driver, pyodbc.drivers())

    if s.fabric_prefer_cli_credential:
        credential = ChainedTokenCredential(AzureCliCredential(), DefaultAzureCredential())
    else:
        credential = DefaultAzureCredential()
    try:
        token = credential.get_token(TOKEN_SCOPE).token
    except Exception as exc:
        log.debug("Azure token failure detail: %s", exc)
        raise RuntimeError(
            "Could not get an Azure (Entra ID) token for Fabric. Locally: install the Azure CLI and run "
            "'az login' (FABRIC_PREFER_CLI_CREDENTIAL=true). On Azure App Service: turn on the web app's "
            "managed identity and give it access to the Fabric workspace (FABRIC_PREFER_CLI_CREDENTIAL=false)."
        ) from None
    if s.fabric_odbc_dsn:
        conn_str = f"DSN={s.fabric_odbc_dsn};Encrypt=yes;TrustServerCertificate=no;"
        if s.fabric_sql_database:
            conn_str += f"Database={s.fabric_sql_database};"
    else:
        conn_str = (
            f"Driver={{{driver}}};Server={s.fabric_sql_server},1433;Database={s.fabric_sql_database};"
            "Encrypt=yes;TrustServerCertificate=no;"
        )
    log.info("FABRIC CONNECT | driver=%r server=%s database=%s", driver,
             s.fabric_sql_server or s.fabric_odbc_dsn, s.fabric_sql_database)
    conn = pyodbc.connect(
        conn_str,
        attrs_before={SQL_COPT_SS_ACCESS_TOKEN: _token_struct(token)},
        timeout=s.fabric_login_timeout_seconds,
    )
    conn.timeout = s.fabric_query_timeout_seconds
    return conn


def _value(v: Any) -> Any:
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", errors="replace")
    return v


def _is_transient(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(m in text for m in _TRANSIENT_MARKERS)


def _execute_once(sql: str, s: Settings) -> ExecutionResult:
    conn = _connect(s)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        if cur.description is None:
            return ExecutionResult(ok=True)
        columns = [c[0] for c in cur.description]
        fetched = cur.fetchmany(s.fabric_max_rows + 1)
        truncated = len(fetched) > s.fabric_max_rows
        rows = [[_value(v) for v in row] for row in fetched[: s.fabric_max_rows]]
        return ExecutionResult(ok=True, columns=columns, rows=rows, truncated=truncated)
    finally:
        conn.close()


# --------------------------------------------------------------------- run
def execute_sql(sql: str, settings: Settings | None = None) -> ExecutionResult:
    """Execute one read-only SELECT on Fabric. Never raises: errors come back in the result."""
    s = settings or get_settings()
    started = time.perf_counter()
    reason = check_read_only(sql)
    if reason:
        return ExecutionResult(ok=False, error=f"Not executed: {reason}")
    if s.fabric_dry_run:
        return ExecutionResult(
            ok=True, columns=["sample_col"], rows=[["FABRIC_DRY_RUN enabled - no live query"]],
            dry_run=True, elapsed_s=0.0,
        )

    attempts = 1 + max(0, s.fabric_max_retries)
    for attempt in range(1, attempts + 1):
        try:
            result = _execute_once(sql, s)
            result.elapsed_s = round(time.perf_counter() - started, 2)
            log.info("FABRIC RESULT | rows=%d truncated=%s elapsed=%ss", len(result.rows), result.truncated, result.elapsed_s)
            return result
        except Exception as exc:
            if attempt < attempts and _is_transient(exc):
                delay = s.fabric_retry_backoff_seconds * (2 ** (attempt - 1))
                log.warning("FABRIC RETRY | attempt %d/%d: %s; retrying in %.1fs", attempt, attempts, exc, delay)
                time.sleep(delay)
                continue
            log.error("FABRIC FAIL | %s: %s", type(exc).__name__, exc)
            return ExecutionResult(
                ok=False, error=f"{type(exc).__name__}: {exc}", elapsed_s=round(time.perf_counter() - started, 2)
            )
    return ExecutionResult(ok=False, error="unreachable")
