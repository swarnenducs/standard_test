"""LangGraph workflow:

    load_ontology -> generate_sql -> syntax_check -> validate_sql -> finalize -> END

Linear on purpose (v1). Every node records failures in state["error"] instead of
raising, so a run always ends with a final_status.
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.llm import StructuredCaller
from app.ontology import OntologyStore, PinnedOntology
from app.prompts import GENERATOR_PROMPT, VALIDATOR_PROMPT
from app.schemas import Gap, GraphState, SQLGeneration, SQLValidation, Status
from app.sql_check import check_syntax, find_unknown_objects

log = logging.getLogger(__name__)


# ----------------------------------------------------------------- status map
def derive_status(
    generation: SQLGeneration | None,
    validation: SQLValidation | None,
    syntax_ok: bool,
    static_unknown: list[str] | None = None,
    error: str | None = None,
) -> Status:
    """Map generator/validator/syntax results to the final status.

    Order of precedence:
      exception, INVALID verdict or undocumented objects -> ERROR
      NOT_GENERATED verdict or generator 'no'            -> GAP
      VALID_WITH_GAPS verdict or generator 'partial'     -> PARTIAL
      VALID verdict and syntax ok                        -> SUCCESS
      VALID verdict but syntax error                     -> ERROR
    """
    if error or validation is None or generation is None:
        return "ERROR"
    if validation.verdict == "INVALID" or static_unknown:
        return "ERROR"
    if validation.verdict == "NOT_GENERATED" or generation.can_generate == "no":
        return "GAP"
    if validation.verdict == "VALID_WITH_GAPS" or generation.can_generate == "partial":
        return "PARTIAL"
    if validation.verdict == "VALID" and syntax_ok:
        return "SUCCESS"
    return "ERROR"


def _fallback_gaps(generation: SQLGeneration) -> list[Gap]:
    """Gaps synthesised from the generator when the validator returned none
    for a GAP/PARTIAL result, so every such row has something actionable."""
    concepts = generation.missing_concepts or ["(unspecified concept)"]
    return [
        Gap(
            gap_type="MISSING_SYNONYM_OR_DEFINITION",
            concept=c,
            description=(
                "The generator could not map this concept to the ontology, and the validator "
                "returned no gap details. Review manually."
            ),
            suggested_ontology_change=(
                f"Map '{c}' to a documented entity/attribute, e.g.\n"
                "entities:\n  - name: <Entity>\n    attributes:\n"
                f"      - {{name: <logical_name>, column: <COLUMN_TO_CONFIRM>, type: <type>, synonyms: [\"{c}\"]}}\n"
                "or add a new entity/metric if no physical object exists."
            ),
            severity="blocking" if generation.can_generate == "no" else "degrading",
        )
        for c in concepts
    ]


# ---------------------------------------------------------------------- graph
def build_graph(store: OntologyStore | PinnedOntology, generate: StructuredCaller, validate: StructuredCaller):
    """Compile the workflow. LLM callers are injected so tests can fake them."""

    def load_ontology(state: GraphState) -> dict[str, Any]:
        try:
            onto = store.get_active()  # cached; re-parsed only after activation changes
            return {"ontology_version": onto.version_label, "ontology_context": onto.context}
        except Exception as exc:
            return {"error": f"load_ontology: {exc}"}

    def generate_sql(state: GraphState) -> dict[str, Any]:
        if state.get("error"):
            return {}
        try:
            messages = GENERATOR_PROMPT.format_messages(
                ontology_context=state["ontology_context"],
                prompt_id=state["prompt_id"],
                prompt_text=state["prompt_text"],
            )
            generation, usage = generate(messages)
            gen = SQLGeneration.model_validate(generation.model_dump())
            if gen.can_generate == "no":
                gen.sql = None
            return {"generation": gen, "token_usage": {**state.get("token_usage", {}), "generator": usage}}
        except Exception as exc:
            log.exception("generate_sql failed")
            return {"error": f"generate_sql: {type(exc).__name__}: {exc}"}

    def syntax_check(state: GraphState) -> dict[str, Any]:
        gen = state.get("generation")
        if not gen or not (gen.sql or "").strip():
            return {"syntax_ok": False, "syntax_error": None, "static_unknown_objects": []}
        ok, err = check_syntax(gen.sql)
        unknown = find_unknown_objects(gen.sql, store.get_active().catalog)
        return {"syntax_ok": ok, "syntax_error": err, "static_unknown_objects": unknown}

    def validate_sql(state: GraphState) -> dict[str, Any]:
        # Runs even when the generator said "no": the validator confirms and details the gap.
        if state.get("error"):
            return {}
        gen = state.get("generation")
        if gen is None or not gen.sql:
            syntax_result = "not run (no SQL generated)"
        elif state.get("syntax_ok"):
            syntax_result = "OK"
        else:
            syntax_result = f"FAILED: {state.get('syntax_error')}"
        unknown = state.get("static_unknown_objects") or []
        try:
            messages = VALIDATOR_PROMPT.format_messages(
                ontology_context=state["ontology_context"],
                prompt_id=state["prompt_id"],
                prompt_text=state["prompt_text"],
                generation_json=gen.model_dump_json(indent=2) if gen else "null",
                syntax_result=syntax_result,
                static_result=", ".join(unknown) if unknown else "none found",
            )
            validation, usage = validate(messages)
            val = SQLValidation.model_validate(validation.model_dump())
            return {"validation": val, "token_usage": {**state.get("token_usage", {}), "validator": usage}}
        except Exception as exc:
            log.exception("validate_sql failed")
            return {"error": f"validate_sql: {type(exc).__name__}: {exc}"}

    def finalize(state: GraphState) -> dict[str, Any]:
        gen, val = state.get("generation"), state.get("validation")
        unknown = state.get("static_unknown_objects") or []
        updates: dict[str, Any] = {}
        if val is not None and unknown:
            # The deterministic check overrides an LLM that missed a hallucination.
            merged = list(dict.fromkeys([*val.hallucinated_objects, *unknown]))
            val = val.model_copy(
                update={"hallucinated_objects": merged, "uses_only_ontology_objects": False, "verdict": "INVALID"}
            )
            updates["validation"] = val
        status = derive_status(gen, val, state.get("syntax_ok", False), unknown, state.get("error"))
        if status in ("GAP", "PARTIAL") and val is not None and not val.gaps and gen is not None:
            updates["validation"] = val.model_copy(update={"gaps": _fallback_gaps(gen)})
        if status in ("ERROR", "GAP") and updates.get("validation", val) is not None:
            current = updates.get("validation", val)
            updates["validation"] = current.model_copy(update={"confidence": 0})
        updates["final_status"] = status
        return updates

    g = StateGraph(GraphState)
    g.add_node("load_ontology", load_ontology)
    g.add_node("generate_sql", generate_sql)
    g.add_node("syntax_check", syntax_check)
    g.add_node("validate_sql", validate_sql)
    g.add_node("finalize", finalize)
    g.add_edge(START, "load_ontology")
    g.add_edge("load_ontology", "generate_sql")
    g.add_edge("generate_sql", "syntax_check")
    g.add_edge("syntax_check", "validate_sql")
    # TODO(v2, optional): conditional edge validate_sql -> generate_sql that regenerates
    # ONCE using the validator's sql_issues / hallucinated_objects as feedback
    # (track an `attempt` counter in state to stop after one retry).
    g.add_edge("validate_sql", "finalize")
    g.add_edge("finalize", END)
    return g.compile()
