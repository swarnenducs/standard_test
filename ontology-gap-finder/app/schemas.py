"""Pydantic models for LLM outputs, graph state and run results."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

Status = Literal["SUCCESS", "PARTIAL", "GAP", "ERROR"]

# Background colour per status for the results table (no emoji, by request).
STATUS_COLOR: dict[str, str] = {
    "SUCCESS": "#DCFCE7",
    "PARTIAL": "#FEF3C7",
    "GAP": "#FEE2E2",
    "ERROR": "#FFEDD5",
}


# ---------------------------------------------------------------- LLM call #1
class SQLGeneration(BaseModel):
    """Structured output of the SQL generator."""

    can_generate: Literal["yes", "partial", "no"] = Field(
        description="yes = full intent answerable; partial = only part; no = nothing maps"
    )
    sql: str | None = Field(
        description="Microsoft Fabric T-SQL. null when can_generate is 'no'."
    )
    entities_used: list[str] = Field(
        description="Ontology entity names (or documented view/procedure names) used"
    )
    columns_used: list[str] = Field(description="Columns used, as 'Entity.COLUMN'")
    assumptions: list[str] = Field(description="Interpretations made of the request")
    missing_concepts: list[str] = Field(
        description="Business concepts from the request that are not in the ontology"
    )
    reasoning: str = Field(description="Short explanation (max ~4 sentences)")


# ---------------------------------------------------------------- LLM call #2
GapType = Literal[
    "MISSING_ENTITY",
    "MISSING_ATTRIBUTE",
    "MISSING_RELATIONSHIP",
    "MISSING_METRIC",
    "MISSING_SYNONYM_OR_DEFINITION",
    "AMBIGUOUS_MAPPING",
    "OUT_OF_DOMAIN",
]


class Gap(BaseModel):
    """One concrete thing missing from the ontology."""

    gap_type: GapType
    concept: str = Field(description="The business concept from the prompt")
    description: str = Field(
        description="What exactly is missing and why it blocks or degrades the SQL"
    )
    suggested_ontology_change: str = Field(
        description="Concrete YAML snippet (in the ontology's own format) or instruction"
    )
    severity: Literal["blocking", "degrading"]


class SQLValidation(BaseModel):
    """Structured output of the SQL validator / gap describer."""

    verdict: Literal["VALID", "VALID_WITH_GAPS", "INVALID", "NOT_GENERATED"]
    covers_intent: bool
    uses_only_ontology_objects: bool
    hallucinated_objects: list[str] = Field(
        description="Tables/views/columns in the SQL that are not in the ontology"
    )
    sql_issues: list[str] = Field(description="Logic, join or dialect issues")
    gaps: list[Gap]
    summary: str = Field(description="1-3 sentence plain-English summary for the data team")
    confidence: int = Field(
        default=0,
        description=(
            "0-100: confidence that the SQL is correct, runs on Fabric and answers the request "
            "using only documented objects. 0 when no SQL was generated."
        ),
    )

    @field_validator("confidence", mode="before")
    @classmethod
    def _to_percent(cls, v):
        """Accept 0-1 fractions or 0-100 percentages; clamp to 0-100."""
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 0
        if 0 < v <= 1:
            v *= 100
        return int(round(min(max(v, 0), 100)))


# ---------------------------------------------------------------- graph state
class GraphState(TypedDict, total=False):
    """State passed between LangGraph nodes."""

    prompt_id: int | str
    prompt_text: str
    ontology_version: str
    ontology_context: str
    generation: SQLGeneration | None
    validation: SQLValidation | None
    syntax_ok: bool
    syntax_error: str | None
    static_unknown_objects: list[str]  # deterministic catalog check (sqlglot)
    token_usage: dict[str, dict[str, Any]]
    error: str | None
    final_status: Status


# ---------------------------------------------------------------- run result
class RunResult(BaseModel):
    """Flattened outcome of running one prompt through the graph."""

    prompt_id: int | str
    prompt_text: str
    ontology_version: str = ""
    final_status: Status
    generation: SQLGeneration | None = None
    validation: SQLValidation | None = None
    syntax_ok: bool = False
    syntax_error: str | None = None
    static_unknown_objects: list[str] = Field(default_factory=list)
    token_usage: dict[str, dict[str, Any]] = Field(default_factory=dict)
    error: str | None = None
    duration_s: float = 0.0

    @property
    def gaps(self) -> list[Gap]:
        """Gaps reported by the validator (empty if validation did not run)."""
        return self.validation.gaps if self.validation else []
