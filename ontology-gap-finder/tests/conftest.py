"""Shared fixtures. No test calls a real LLM: callers are replaced by fakes."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ontology import OntologyStore  # noqa: E402
from app.schemas import Gap, SQLGeneration, SQLValidation  # noqa: E402

ONTOLOGY_FILE = ROOT / "ontology.yml"


@pytest.fixture
def store(tmp_path: Path) -> OntologyStore:
    return OntologyStore(tmp_path / "ontology", default_file=ONTOLOGY_FILE)


class FakeCaller:
    """Returns a preset structured output and records the messages it received."""

    def __init__(self, output):
        self.output = output
        self.calls: list = []

    def __call__(self, messages):
        self.calls.append(messages)
        if isinstance(self.output, Exception):
            raise self.output
        return self.output, {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


def make_gen(can: str, sql: str | None, missing: list[str] | None = None) -> SQLGeneration:
    return SQLGeneration(
        can_generate=can,
        sql=sql,
        entities_used=["Claim"] if sql else [],
        columns_used=[],
        assumptions=[],
        missing_concepts=missing or [],
        reasoning="test",
    )


def make_val(verdict: str, gaps: list[Gap] | None = None, hallucinated: list[str] | None = None) -> SQLValidation:
    return SQLValidation(
        verdict=verdict,
        covers_intent=verdict == "VALID",
        uses_only_ontology_objects=not hallucinated,
        hallucinated_objects=hallucinated or [],
        sql_issues=[],
        gaps=gaps or [],
        summary="test summary",
    )


def make_gap(concept: str = "model registry", gap_type: str = "OUT_OF_DOMAIN") -> Gap:
    return Gap(
        gap_type=gap_type,
        concept=concept,
        description="not in ontology",
        suggested_ontology_change="entities:\n  - name: Model\n    table_name: <TO_CONFIRM>",
        severity="blocking",
    )


VALID_SQL = (
    "SELECT TOP 10 c.CLAIM_FINALISED_AGREEMENT, SUM(c.CLAIM_SUB_TOTAL_2) AS revenue "
    "FROM dbo.fact_claims c WHERE c.CLAIM_POSTING_STATUS = '2' "
    "GROUP BY c.CLAIM_FINALISED_AGREEMENT ORDER BY revenue DESC"
)
