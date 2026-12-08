import pytest

from app.graph import build_graph, derive_status
from app.runner import gap_type_counts, run_batch, run_prompt, save_results_csv, save_results_json, top_missing_concepts
from app.sql_check import check_syntax, find_unknown_objects
from tests.conftest import VALID_SQL, FakeCaller, make_gap, make_gen, make_val


# ------------------------------------------------------------ status mapping
@pytest.mark.parametrize(
    "gen_can, sql, verdict, syntax_ok, unknown, error, expected",
    [
        ("yes", VALID_SQL, "VALID", True, [], None, "SUCCESS"),
        ("yes", VALID_SQL, "VALID_WITH_GAPS", True, [], None, "PARTIAL"),
        ("partial", VALID_SQL, "VALID", True, [], None, "PARTIAL"),
        ("no", None, "NOT_GENERATED", False, [], None, "GAP"),
        ("no", None, "VALID", False, [], None, "GAP"),
        ("yes", VALID_SQL, "NOT_GENERATED", True, [], None, "GAP"),
        ("yes", VALID_SQL, "INVALID", True, [], None, "ERROR"),
        ("yes", VALID_SQL, "VALID", True, ["table dbo.x"], None, "ERROR"),
        ("yes", VALID_SQL, "VALID", True, [], "boom", "ERROR"),
        ("yes", VALID_SQL, "VALID", False, [], None, "ERROR"),
    ],
)
def test_derive_status(gen_can, sql, verdict, syntax_ok, unknown, error, expected):
    assert derive_status(make_gen(gen_can, sql), make_val(verdict), syntax_ok, unknown, error) == expected


def test_derive_status_missing_validation_is_error():
    assert derive_status(make_gen("yes", VALID_SQL), None, True) == "ERROR"


# ------------------------------------------------------------- graph runs
def _run(store, gen, val, prompt="revenue by agreement"):
    g, v = FakeCaller(gen), FakeCaller(val)
    graph = build_graph(store, g, v)
    return run_prompt(graph, 1, prompt), g, v


def test_success_case(store):
    res, g, v = _run(store, make_gen("yes", VALID_SQL), make_val("VALID"))
    assert res.final_status == "SUCCESS"
    assert res.syntax_ok and not res.static_unknown_objects
    assert len(g.calls) == 1 and len(v.calls) == 1
    assert "dbo.fact_claims" in g.calls[0][0].content  # ontology context is in the system prompt
    assert res.token_usage["generator"]["total_tokens"] == 15


def test_partial_case(store):
    res, _, _ = _run(
        store,
        make_gen("partial", VALID_SQL, ["forecast"]),
        make_val("VALID_WITH_GAPS", [make_gap("forecast", "MISSING_METRIC")]),
    )
    assert res.final_status == "PARTIAL"
    assert res.gaps[0].concept == "forecast"


def test_full_gap_case_validator_still_runs(store):
    res, _, v = _run(
        store,
        make_gen("no", "SELECT 1", ["model registry"]),  # sql is forced to None for "no"
        make_val("NOT_GENERATED", [make_gap()]),
        prompt="MLflow model registry",
    )
    assert res.final_status == "GAP"
    assert res.generation.sql is None
    assert len(v.calls) == 1
    assert "not run (no SQL generated)" in v.calls[0][-1].content
    assert res.gaps and res.gaps[0].suggested_ontology_change


def test_gap_without_validator_gaps_gets_fallback(store):
    res, _, _ = _run(store, make_gen("no", None, ["API latency"]), make_val("NOT_GENERATED"))
    assert res.final_status == "GAP"
    assert res.gaps[0].concept == "API latency"
    assert res.gaps[0].suggested_ontology_change


def test_hallucinated_column_flagged_even_if_validator_misses_it(store):
    bad_sql = "SELECT c.MODEL_VERSION, SUM(c.CLAIM_SUB_TOTAL_2) AS r FROM dbo.fact_claims c GROUP BY c.MODEL_VERSION"
    res, _, v = _run(store, make_gen("yes", bad_sql), make_val("VALID"))
    assert res.final_status == "ERROR"
    assert res.validation.verdict == "INVALID"
    assert any("MODEL_VERSION" in o for o in res.validation.hallucinated_objects)
    assert "MODEL_VERSION" in v.calls[0][-1].content  # static result passed to the validator


def test_hallucinated_table_flagged_by_validator(store):
    res, _, _ = _run(
        store,
        make_gen("yes", "SELECT run_id FROM dbo.mlflow_runs"),
        make_val("INVALID", hallucinated=["dbo.mlflow_runs"]),
    )
    assert res.final_status == "ERROR"
    assert "table dbo.mlflow_runs" in res.static_unknown_objects


def test_llm_exception_gives_error(store):
    res, _, v = _run(store, RuntimeError("rate limited"), make_val("VALID"))
    assert res.final_status == "ERROR"
    assert "rate limited" in res.error
    assert not v.calls


def test_batch_export_and_aggregates(store, tmp_path):
    graph = build_graph(store, FakeCaller(make_gen("no", None, ["tracing"])), FakeCaller(make_val("NOT_GENERATED", [make_gap("Tracing")])))
    prompts = [{"id": i, "description": f"p{i}"} for i in range(3)]
    seen = []
    results = run_batch(graph, prompts, max_concurrency=2, on_progress=lambda d, t, r: seen.append(d))
    assert [r.prompt_id for r in results] == [0, 1, 2]
    assert sorted(seen) == [1, 2, 3]
    assert gap_type_counts(results) == [("OUT_OF_DOMAIN", 3, 3)]
    assert top_missing_concepts(results)[0]["prompts_affected"] == 3
    j = save_results_json(results, tmp_path, "t")
    c = save_results_csv(results, tmp_path, "t")
    import csv

    with c.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert j.exists() and len(rows) == 3 and rows[0]["concept"] == "Tracing"


# ------------------------------------------------------------- sql checks
def test_sql_checks(store):
    cat = store.get_active().catalog
    assert check_syntax(VALID_SQL) == (True, None)
    assert check_syntax("SELEC FROM")[0] is False
    assert find_unknown_objects(VALID_SQL, cat) == []
    assert find_unknown_objects("SELECT * FROM dbo.vw_pricing_anomaly", cat) == []
    assert find_unknown_objects("EXEC dbo.usp_nope", cat) == ["procedure dbo.usp_nope"]
    cte = "WITH x AS (SELECT CUSTOMER_NUM FROM dbo.dim_customer) SELECT x.CUSTOMER_NUM FROM x"
    assert find_unknown_objects(cte, cat) == []


def test_confidence_kept_for_success_and_zeroed_for_gap(store):
    ok = make_val("VALID"); ok.confidence = 88
    res, _, _ = _run(store, make_gen("yes", VALID_SQL), ok)
    assert res.final_status == "SUCCESS" and res.validation.confidence == 88
    gap = make_val("NOT_GENERATED", [make_gap()]); gap.confidence = 40
    res, _, _ = _run(store, make_gen("no", None, ["x"]), gap)
    assert res.final_status == "GAP" and res.validation.confidence == 0
