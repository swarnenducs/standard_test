import pytest

from app.config import Settings
from app.fabric import ExecutionResult, check_read_only, execute_sql, resolve_driver
from app.schemas import SQLValidation
from app.ui import execution_reply


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
    "SELECT TOP 10 CLAIM_NUM FROM dbo.fact_claims",
    "SELECT 1 UNION ALL SELECT 2",
])
def test_read_only_allowed(sql):
    assert check_read_only(sql) is None


@pytest.mark.parametrize("sql", [
    "DELETE FROM dbo.fact_claims",
    "UPDATE dbo.fact_claims SET CLAIM_NUM = '1'",
    "INSERT INTO t VALUES (1)",
    "SELECT a INTO new_table FROM t",
    "SELECT 1; DROP TABLE t",
    "DROP TABLE t",
    "TRUNCATE TABLE t",
    "EXEC dbo.usp_customer_selection",
    "MERGE t USING s ON 1 = 1 WHEN MATCHED THEN DELETE;",
    "",
])
def test_read_only_blocked(sql):
    assert check_read_only(sql)


def test_resolve_driver_prefers_newest_modern():
    assert resolve_driver("ODBC Driver 18 for SQL Server", ["SQL Server", "ODBC Driver 18 for SQL Server"]) == "ODBC Driver 18 for SQL Server"
    assert resolve_driver("missing", ["ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server"]) == "ODBC Driver 18 for SQL Server"
    with pytest.raises(RuntimeError, match="ODBC Driver 18"):
        resolve_driver("ODBC Driver 18 for SQL Server", ["SQL Server"])


def test_execute_dry_run_and_guard_without_connecting():
    s = Settings(_env_file=None, fabric_dry_run=True)
    res = execute_sql("SELECT 1", s)
    assert res.ok and res.dry_run and res.rows
    blocked = execute_sql("DELETE FROM t", s)
    assert not blocked.ok and "Not executed" in blocked.error


def test_execute_reports_missing_config():
    s = Settings(_env_file=None, fabric_dry_run=False, fabric_sql_server="", fabric_sql_database="", fabric_odbc_dsn="")
    res = execute_sql("SELECT 1", s)
    assert not res.ok and "FABRIC_SQL_SERVER" in res.error


def test_execution_reply_table():
    res = ExecutionResult(ok=True, columns=["a", "b"], rows=[[1, "x|y"], [2, None]], elapsed_s=0.5)
    msg = execution_reply("1. Prompt 1", res)["content"]
    assert "2 row(s)" in msg and "| a | b |" in msg and "x\|y" in msg


@pytest.mark.parametrize("raw, expected", [(0.85, 85), (85, 85), (120, 100), (-3, 0), ("90", 90), (None, 0)])
def test_confidence_normalised(raw, expected):
    v = SQLValidation(verdict="VALID", covers_intent=True, uses_only_ontology_objects=True,
                      hallucinated_objects=[], sql_issues=[], gaps=[], summary="s", confidence=raw)
    assert v.confidence == expected


def test_settings_use_fabric_flow_platform_names(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://x.openai.azure.com/openai/v1")
    monkeypatch.setenv("AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "gpt-4.1-mini")
    monkeypatch.setenv("LLM_PROVIDER", "auto")
    monkeypatch.setenv("FABRIC_SQL_SERVER", "srv.datawarehouse.fabric.microsoft.com")
    monkeypatch.setenv("FABRIC_SQL_DATABASE", "lh")
    monkeypatch.setenv("FABRIC_QUERY_TIMEOUT_SECONDS", "90")
    s = Settings(_env_file=None)
    assert s.resolved_provider == "azure_openai" and s.is_foundry_openai_v1
    assert s.azure_openai_deployment == "gpt-4.1-mini"
    assert s.fabric_configured and s.fabric_query_timeout_seconds == 90
