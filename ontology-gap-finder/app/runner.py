"""Run prompts through the graph, collect results, export and aggregate them."""

from __future__ import annotations

import csv
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from app.schemas import RunResult


def load_prompts(path: Path) -> list[dict[str, Any]]:
    """Load the prompt list ([{id, description}, ...])."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def run_prompt(graph, prompt_id: int | str, prompt_text: str) -> RunResult:
    """Run one prompt. Never raises: unexpected failures become ERROR results."""
    start = time.perf_counter()
    try:
        state = graph.invoke({"prompt_id": prompt_id, "prompt_text": prompt_text, "token_usage": {}})
        return RunResult(
            prompt_id=prompt_id,
            prompt_text=prompt_text,
            ontology_version=state.get("ontology_version", ""),
            final_status=state.get("final_status", "ERROR"),
            generation=state.get("generation"),
            validation=state.get("validation"),
            syntax_ok=state.get("syntax_ok", False),
            syntax_error=state.get("syntax_error"),
            static_unknown_objects=state.get("static_unknown_objects") or [],
            token_usage=state.get("token_usage") or {},
            error=state.get("error"),
            duration_s=round(time.perf_counter() - start, 2),
        )
    except Exception as exc:
        return RunResult(
            prompt_id=prompt_id,
            prompt_text=prompt_text,
            final_status="ERROR",
            error=f"{type(exc).__name__}: {exc}",
            duration_s=round(time.perf_counter() - start, 2),
        )


def iter_batch(graph, prompts: list[dict[str, Any]], max_concurrency: int = 1) -> Iterator[tuple[int, RunResult]]:
    """Yield (input index, result) as each prompt finishes (input order when max_concurrency == 1)."""
    if max_concurrency <= 1:
        for i, p in enumerate(prompts):
            yield i, run_prompt(graph, p["id"], p["description"])
        return
    with ThreadPoolExecutor(max_workers=max_concurrency) as pool:
        futures = {pool.submit(run_prompt, graph, p["id"], p["description"]): i for i, p in enumerate(prompts)}
        for fut in as_completed(futures):
            yield futures[fut], fut.result()


def run_batch(
    graph,
    prompts: list[dict[str, Any]],
    max_concurrency: int = 1,
    on_progress: Callable[[int, int, RunResult], None] | None = None,
) -> list[RunResult]:
    """Run prompts (sequentially when max_concurrency == 1). Results keep input order."""
    results: list[RunResult | None] = [None] * len(prompts)
    for done, (i, result) in enumerate(iter_batch(graph, prompts, max_concurrency), 1):
        results[i] = result
        if on_progress:
            on_progress(done, len(prompts), result)
    return [r for r in results if r is not None]


# ---------------------------------------------------------------------- export
def save_results_json(results: list[RunResult], results_dir: Path, stamp: str | None = None) -> Path:
    """Write full results to <results_dir>/<timestamp>.json."""
    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    path = results_dir / f"{stamp}.json"
    path.write_text(
        json.dumps([r.model_dump(mode="json") for r in results], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


CSV_COLUMNS = [
    "prompt_id", "prompt_text", "final_status", "confidence", "verdict", "can_generate", "summary",
    "gap_type", "concept", "severity", "gap_description", "suggested_ontology_change",
    "hallucinated_objects", "sql", "ontology_version",
]


def save_results_csv(results: list[RunResult], results_dir: Path, stamp: str | None = None) -> Path:
    """Write one CSV row per gap (prompts without gaps get one row with empty gap fields)."""
    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    path = results_dir / f"{stamp}_gaps.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for r in results:
            base = {
                "prompt_id": r.prompt_id,
                "prompt_text": r.prompt_text,
                "final_status": r.final_status,
                "confidence": r.validation.confidence if r.validation and r.final_status in ("SUCCESS", "PARTIAL") else "",
                "verdict": r.validation.verdict if r.validation else "",
                "can_generate": r.generation.can_generate if r.generation else "",
                "summary": r.validation.summary if r.validation else (r.error or ""),
                "hallucinated_objects": "; ".join(r.validation.hallucinated_objects) if r.validation else "",
                "sql": (r.generation.sql or "") if r.generation else "",
                "ontology_version": r.ontology_version,
            }
            if not r.gaps:
                writer.writerow(base)
            for g in r.gaps:
                writer.writerow(
                    {
                        **base,
                        "gap_type": g.gap_type,
                        "concept": g.concept,
                        "severity": g.severity,
                        "gap_description": g.description,
                        "suggested_ontology_change": g.suggested_ontology_change,
                    }
                )
    return path


# ------------------------------------------------------------------ aggregates
def gap_type_counts(results: list[RunResult]) -> list[tuple[str, int, int]]:
    """[(gap_type, gap_count, prompts_affected)] sorted by gap_count desc."""
    counts: Counter[str] = Counter()
    prompts: dict[str, set] = defaultdict(set)
    for r in results:
        for g in r.gaps:
            counts[g.gap_type] += 1
            prompts[g.gap_type].add(r.prompt_id)
    return [(t, n, len(prompts[t])) for t, n in counts.most_common()]


def top_missing_concepts(results: list[RunResult], limit: int = 30) -> list[dict[str, Any]]:
    """Concepts missing across prompts, ranked by how many prompts they block/degrade."""
    buckets: dict[str, dict[str, Any]] = {}
    for r in results:
        for g in r.gaps:
            key = " ".join(g.concept.lower().split())
            b = buckets.setdefault(
                key,
                {"concept": g.concept, "prompts": set(), "blocking": 0, "types": Counter(), "suggestion": g.suggested_ontology_change},
            )
            b["prompts"].add(r.prompt_id)
            b["blocking"] += g.severity == "blocking"
            b["types"][g.gap_type] += 1
    rows = [
        {
            "concept": b["concept"],
            "prompts_affected": len(b["prompts"]),
            "prompt_ids": ", ".join(str(p) for p in sorted(b["prompts"], key=str)),
            "blocking_count": b["blocking"],
            "gap_types": ", ".join(t for t, _ in b["types"].most_common()),
            "example_suggestion": b["suggestion"],
        }
        for b in buckets.values()
    ]
    rows.sort(key=lambda x: (-x["prompts_affected"], -x["blocking_count"], x["concept"].lower()))
    return rows[:limit]
