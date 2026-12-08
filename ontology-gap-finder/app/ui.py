"""Gradio UI: prompt list (left sidebar), chat-style run area, Ontology and Gap summary tabs."""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime
from typing import Any

import gradio as gr
import pandas as pd

from app.config import Settings, get_settings
from app.fabric import ExecutionResult, execute_sql
from app.graph import build_graph
from app.llm import default_callers
from app.ontology import LoadedOntology, OntologyError, OntologyStore, PinnedOntology
from app.runner import (
    gap_type_counts,
    iter_batch,
    load_prompts,
    run_prompt,
    save_results_csv,
    save_results_json,
    top_missing_concepts,
)
from app.schemas import STATUS_COLOR, RunResult
from app.theme import CSS, theme

log = logging.getLogger(__name__)

RESULT_COLUMNS = ["id", "prompt", "status", "confidence", "#gaps", "gap types", "summary"]
EXECUTABLE = ("SUCCESS", "PARTIAL")
CHAT_RESULT_ROWS = 15
GAP_COLUMNS = ["gap_type", "concept", "description", "suggested ontology change", "severity"]


def _truncate(text: str, n: int = 80) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 3] + "..."


def _stamp() -> str:
    """Timestamp plus a short random suffix, so two users never share a file name."""
    return f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


class AppContext:
    """Holds the ontology store and the (lazily built) compiled graph."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.store = OntologyStore(
            settings.path(settings.ontology_dir), default_file=settings.path(settings.default_ontology_file)
        )
        self.prompts = load_prompts(settings.path(settings.prompts_file))
        self._callers = None
        self._lock = threading.Lock()

    def graph_for_run(self) -> tuple[Any, LoadedOntology]:
        """A graph pinned to the ontology active *now*.

        Several users share this app. Pinning means an upload by someone else
        during a batch does not change the ontology used by that batch. LLM
        clients are created once (on first run, so the UI starts without
        credentials) and shared; compiling the small graph per run is cheap.
        """
        with self._lock:
            if self._callers is None:
                self._callers = default_callers(self.settings)
        snapshot = self.store.get_active()
        generate, validate = self._callers
        return build_graph(PinnedOntology(snapshot), generate, validate), snapshot

    def header_markdown(self) -> str:
        """Gradient page header (same look as the Ontology-Fabric NL2SQL UI)."""
        try:
            onto = self.store.get_active()
            sub = f"Active ontology: {onto.file_name} · version {onto.data['ontology'].get('version')} · activated {onto.activated_at}"
        except OntologyError as exc:
            sub = f"No valid active ontology: {exc}"
        return (
            "## Ontology Gap Finder <span class='env-badge'>Microsoft Fabric</span>\n"
            f"{sub}"
        )

    def version_markdown(self) -> str:
        try:
            onto = self.store.get_active()
            return f"**Active ontology:** `{onto.file_name}` (ontology version {onto.data['ontology'].get('version')}, activated {onto.activated_at})"
        except OntologyError as exc:
            return f"**No valid active ontology:** {exc}"


# ------------------------------------------------------------------ renderers
def results_table(results: list[RunResult]):
    """Results as a styled DataFrame, status cell coloured per status."""
    rows = [
        {
            "id": r.prompt_id,
            "prompt": _truncate(r.prompt_text),
            "status": r.final_status,
            "confidence": f"{r.validation.confidence}%" if r.validation and r.final_status in EXECUTABLE else "",
            "#gaps": len(r.gaps),
            "gap types": ", ".join(sorted({g.gap_type for g in r.gaps})),
            "summary": r.validation.summary if r.validation else (r.error or ""),
        }
        for r in results
    ]
    df = pd.DataFrame(rows, columns=RESULT_COLUMNS)
    if df.empty:
        return df
    return df.style.map(lambda v: f"background-color: {STATUS_COLOR.get(v, '')}", subset=["status"])


def detail_view(r: RunResult) -> tuple[str, str, str, pd.DataFrame]:
    """(prompt markdown, SQL, checks markdown, gaps DataFrame) for one result."""
    prompt_md = f"### Prompt {r.prompt_id}: {r.final_status}\n\n{r.prompt_text}"
    gen, val = r.generation, r.validation
    sql = gen.sql if gen and gen.sql else "-- SQL not generated"

    lines = []
    if r.error:
        lines.append(f"**Run error:** `{r.error}`")
    if gen:
        lines.append(f"**Generator:** can_generate = `{gen.can_generate}`. {gen.reasoning}")
    if gen and gen.sql:
        lines.append("**Syntax check (sqlglot, tsql):** " + ("OK" if r.syntax_ok else f"FAILED: `{r.syntax_error}`"))
    else:
        lines.append("**Syntax check:** not run (no SQL)")
    if val:
        lines.append(f"**Validation verdict:** `{val.verdict}`, covers intent: {val.covers_intent}")
        if r.final_status in EXECUTABLE:
            lines.append(f"**Confidence:** {val.confidence}%")
        lines.append(f"**Summary:** {val.summary}")
        if val.hallucinated_objects:
            lines.append("**Hallucinated / undocumented objects:** " + ", ".join(f"`{o}`" for o in val.hallucinated_objects))
        if val.sql_issues:
            lines.append("**SQL issues:**\n" + "\n".join(f"- {i}" for i in val.sql_issues))
    if gen and gen.assumptions:
        lines.append("**Assumptions:**\n" + "\n".join(f"- {a}" for a in gen.assumptions))
    if gen and gen.missing_concepts:
        lines.append("**Missing concepts (generator):** " + ", ".join(gen.missing_concepts))
    if gen and (gen.entities_used or gen.columns_used):
        lines.append(f"**Entities used:** {', '.join(gen.entities_used) or '-'}  \n**Columns used:** {', '.join(gen.columns_used) or '-'}")
    usage = ", ".join(f"{k}: {v.get('total_tokens', '?')} tokens" for k, v in r.token_usage.items())
    lines.append(f"**Token usage:** {usage or '-'}; duration {r.duration_s}s  \n**Ontology:** {r.ontology_version}")

    gaps = pd.DataFrame(
        [[g.gap_type, g.concept, g.description, g.suggested_ontology_change, g.severity] for g in r.gaps],
        columns=GAP_COLUMNS,
    )
    return prompt_md, sql, "\n\n".join(lines), gaps


def summary_tables(results: list[RunResult]) -> tuple[str, pd.DataFrame, pd.DataFrame]:
    if not results:
        return "No run yet.", pd.DataFrame(), pd.DataFrame()
    status_counts = pd.Series([r.final_status for r in results]).value_counts().to_dict()
    head = f"**Latest run:** {len(results)} prompts. " + ", ".join(f"{k}: {v}" for k, v in status_counts.items())
    by_type = pd.DataFrame(gap_type_counts(results), columns=["gap_type", "gap_count", "prompts_affected"])
    concepts = pd.DataFrame(top_missing_concepts(results))
    return head, by_type, concepts


# --------------------------------------------------------------------- chat
def chat_prompt(prompt_id: int | str, text: str) -> dict[str, str]:
    """User-side chat message for one prompt."""
    label = "Custom prompt" if prompt_id == "custom" else f"Prompt {prompt_id}"
    return {"role": "user", "content": f"**{label}**\n\n{text}"}


def chat_reply(r: RunResult) -> dict[str, str]:
    """Assistant-side chat message: status, summary, SQL and gaps for one result."""
    gen, val = r.generation, r.validation
    head = f"<span class='status-badge status-{r.final_status.lower()}'>{r.final_status}</span>"
    if val and r.final_status in EXECUTABLE:
        head += f" &nbsp;confidence **{val.confidence}%**"
    if val:
        head += f" · verdict `{val.verdict}` · {len(r.gaps)} gap(s)"
    parts = [head]
    if val:
        parts.append(val.summary)
    if r.error:
        parts.append(f"**Run error:** `{r.error}`")
    if gen and gen.sql:
        parts.append(f"```sql\n{gen.sql.strip()}\n```")
        if not r.syntax_ok:
            parts.append(f"**Syntax check failed:** `{r.syntax_error}`")
    elif gen:
        parts.append("_SQL not generated._")
    if val and val.hallucinated_objects:
        parts.append("**Undocumented objects:** " + ", ".join(f"`{o}`" for o in val.hallucinated_objects))
    if val and val.sql_issues:
        parts.append("**SQL issues:**\n" + "\n".join(f"- {i}" for i in val.sql_issues))
    for n, g in enumerate(r.gaps, 1):
        parts.append(
            f"**Gap {n}: {g.gap_type}** · {g.concept} · _{g.severity}_\n\n{g.description}\n\n"
            f"Suggested ontology change:\n```yaml\n{g.suggested_ontology_change.strip()}\n```"
        )
    tokens = sum(int(v.get("total_tokens") or 0) for v in r.token_usage.values())
    parts.append(f"<sub>{tokens:,} tokens · {r.duration_s}s</sub>")
    return {"role": "assistant", "content": "\n\n".join(parts)}


PENDING = {"role": "assistant", "content": "_Generating SQL and validating against the ontology..._"}


def executable_label(n: int, r: RunResult) -> str:
    """Dropdown label for a result whose SQL can be executed."""
    conf = r.validation.confidence if r.validation else 0
    return f"{n}. Prompt {r.prompt_id} - {r.final_status} - confidence {conf}% - {_truncate(r.prompt_text, 50)}"


def _cell(v: Any) -> str:
    return "" if v is None else str(v).replace("|", "\\|").replace("\n", " ")


def execution_reply(label: str, res: ExecutionResult) -> dict[str, str]:
    """Assistant chat message for a Fabric execution: row count, timing and the first rows."""
    if not res.ok:
        return {"role": "assistant", "content": f"**Fabric execution failed**\n\n`{res.error}`"}
    note = " (FABRIC_DRY_RUN - no live query)" if res.dry_run else ""
    more = " (more rows exist; capped at FABRIC_MAX_ROWS)" if res.truncated else ""
    head = f"**Fabric result{note}:** {len(res.rows)} row(s){more} in {res.elapsed_s}s"
    if not res.columns:
        return {"role": "assistant", "content": head + "\n\nStatement returned no result set."}
    shown = res.rows[:CHAT_RESULT_ROWS]
    table = ["| " + " | ".join(_cell(c) for c in res.columns) + " |", "|" + "---|" * len(res.columns)]
    table += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in shown]
    tail = f"\n\n_Showing {len(shown)} of {len(res.rows)} rows here; all fetched rows are in the table below the chat._" if len(res.rows) > len(shown) else ""
    return {"role": "assistant", "content": head + "\n\n" + "\n".join(table) + tail}


# ------------------------------------------------------------------------ app
def build_app(settings: Settings | None = None) -> gr.Blocks:
    """Create the Gradio Blocks app: prompt list on the left, chat in the centre."""
    ctx = AppContext(settings or get_settings())
    choices = [(f"{p['id']} - {_truncate(p['description'], 70)}", str(p["id"])) for p in ctx.prompts]
    by_id = {str(p["id"]): p for p in ctx.prompts}

    with gr.Blocks(title="Ontology Gap Finder", theme=theme(), css=CSS, analytics_enabled=False) as demo:
        results_state = gr.State([])
        exec_state = gr.State({})  # dropdown label -> SQL, for this browser session

        # ------------------------------------------------- left: prompt list
        with gr.Sidebar(label="Prompts", open=True, width=380):
            gr.Markdown(f"### Prompts ({len(ctx.prompts)})")
            with gr.Row():
                select_all = gr.Button("Select all", size="sm")
                clear_all = gr.Button("Clear", size="sm")
            selected = gr.CheckboxGroup(choices=choices, show_label=False, elem_classes=["prompt-list"])
            run_btn = gr.Button("Run selected", variant="primary")

        # ----------------------------------------------------- centre
        version_md = gr.Markdown(ctx.header_markdown(), elem_classes=["app-header"])

        with gr.Tab("Run prompts"):
            chatbot = gr.Chatbot(
                type="messages",
                height=600,
                layout="bubble",
                show_copy_button=True,
                label="Gap finder",
                placeholder="Tick prompts on the left and click **Send**, or type your own question below.",
            )
            with gr.Row():
                custom = gr.Textbox(
                    placeholder="Type a question, or just click Send to run the prompts ticked on the left...", show_label=False, container=False, scale=6
                )
                send_btn = gr.Button("Send", variant="primary", scale=1)
            with gr.Row():
                clear_chat = gr.Button("Clear chat", size="sm")
                export_btn = gr.Button("Export CSV + JSON", size="sm")
            run_status = gr.Markdown(elem_classes=["api-activity"])
            with gr.Row():
                exec_choice = gr.Dropdown(
                    choices=[],
                    label="SQL to execute in Fabric (SUCCESS / PARTIAL results)",
                    info=(
                        f"Read-only SELECT only, max {ctx.settings.fabric_max_rows} rows."
                        if ctx.settings.fabric_configured
                        else "Fabric is not configured: set FABRIC_SQL_SERVER and FABRIC_SQL_DATABASE."
                    ),
                    scale=5,
                )
                exec_btn = gr.Button("Execute in Fabric", variant="secondary", scale=1)
            exec_df = gr.Dataframe(label="Fabric query result", interactive=False, wrap=True, visible=False)
            export_files = gr.File(label="Exports", file_count="multiple", interactive=False)
            with gr.Accordion("Results table and details (latest run)", open=False):
                results_df = gr.Dataframe(
                    headers=RESULT_COLUMNS, interactive=False, wrap=True, label="Results (select a row for details)"
                )
                d_prompt = gr.Markdown("Select a result row.")
                d_sql = gr.Code(language="sql", label="Generated SQL", interactive=False)
                d_checks = gr.Markdown()
                d_gaps = gr.Dataframe(headers=GAP_COLUMNS, interactive=False, wrap=True, label="Gaps")

        with gr.Tab("Ontology"):
            onto_version_md = gr.Markdown(ctx.version_markdown())
            with gr.Row():
                upload = gr.File(label="Upload new ontology.yml", file_types=[".yml", ".yaml"], type="filepath")
                with gr.Column():
                    upload_btn = gr.Button("Validate and activate", variant="primary")
                    versions = gr.Dropdown(
                        choices=ctx.store.list_versions(), value=ctx.store.active_file(), label="Versions"
                    )
                    activate_btn = gr.Button("Switch to selected version")
            upload_msg = gr.Markdown()
            viewer = gr.Code(value=ctx.store.read_text(), language="yaml", label="Active ontology (read-only)", interactive=False)

        with gr.Tab("Gap summary"):
            refresh_btn = gr.Button("Refresh", size="sm")
            sum_head = gr.Markdown("No run yet.")
            sum_types = gr.Dataframe(label="Gaps by type", interactive=False)
            sum_concepts = gr.Dataframe(
                label="Most frequently missing concepts (ontology additions that unblock the most prompts)",
                interactive=False,
                wrap=True,
            )

        # ---------------------------------------------------------- handlers
        run_outputs = [
            chatbot, results_state, results_df, run_status, version_md, sum_head, sum_types, sum_concepts,
            custom, selected, exec_state, exec_choice,
        ]
        keep = gr.update()

        def do_run(ids: list[str], custom_text: str, history: list[dict], executable: dict[str, str]):
            """Run prompts and stream each result into the chat as it finishes."""
            prompts = [{"id": by_id[i]["id"], "description": by_id[i]["description"]} for i in ids or []]
            if custom_text and custom_text.strip():
                prompts.append({"id": "custom", "description": custom_text.strip()})
            if not prompts:
                raise gr.Error("Select at least one prompt on the left or type a question.")
            try:
                graph, snapshot = ctx.graph_for_run()
            except OntologyError as exc:
                raise gr.Error(f"No valid active ontology: {exc}") from exc
            except Exception as exc:
                raise gr.Error(f"LLM is not configured: {exc}") from exc

            history = list(history or [])
            executable = dict(executable or {})

            def remember(r: RunResult):
                """Offer the SQL of a SUCCESS / PARTIAL result for execution."""
                if r.final_status in EXECUTABLE and r.generation and r.generation.sql:
                    executable[executable_label(len(executable) + 1, r)] = r.generation.sql

            def exec_update():
                labels = list(executable)
                return gr.update(choices=labels, value=labels[-1] if labels else None)

            total = len(prompts)
            results: list[RunResult | None] = [None] * total
            if ctx.settings.max_concurrency <= 1:
                for i, p in enumerate(prompts):
                    history += [chat_prompt(p["id"], p["description"]), dict(PENDING)]
                    yield history, keep, keep, f"Running {i + 1}/{total}...", keep, keep, keep, keep, "", [], keep, keep
                    results[i] = run_prompt(graph, p["id"], p["description"])
                    history[-1] = chat_reply(results[i])
                    remember(results[i])
                    yield history, keep, keep, f"Done {i + 1}/{total}", keep, keep, keep, keep, "", [], executable, exec_update()
            else:
                for done, (i, r) in enumerate(iter_batch(graph, prompts, ctx.settings.max_concurrency), 1):
                    results[i] = r
                    history += [chat_prompt(r.prompt_id, r.prompt_text), chat_reply(r)]
                    remember(r)
                    yield history, keep, keep, f"Done {done}/{total}", keep, keep, keep, keep, "", [], executable, exec_update()

            final = [r for r in results if r is not None]
            path = save_results_json(final, ctx.settings.path(ctx.settings.results_dir), _stamp())
            counts = pd.Series([r.final_status for r in final]).value_counts().to_dict()
            msg = (
                f"Done: {len(final)} prompts ({', '.join(f'{k}: {v}' for k, v in counts.items())}) "
                f"against {snapshot.file_name}. Saved to {path.name}."
            )
            head, by_type, concepts = summary_tables(final)
            yield (
                history, final, results_table(final), msg, ctx.header_markdown(), head, by_type, concepts,
                "", [], executable, exec_update(),
            )

        # Send, Enter and "Run selected" all fire the ticked prompts plus any typed question.
        run_inputs = [selected, custom, chatbot, exec_state]
        send_btn.click(do_run, run_inputs, run_outputs, api_name="send")
        custom.submit(do_run, run_inputs, run_outputs, api_name=False)
        run_btn.click(do_run, run_inputs, run_outputs, api_name=False)
        select_all.click(lambda: [v for _, v in choices], None, selected)
        clear_all.click(lambda: [], None, selected)
        clear_chat.click(lambda: ([], ""), None, [chatbot, run_status])

        def do_execute(label: str | None, executable: dict[str, str], history: list[dict]):
            """Run the chosen SQL on Fabric (read-only) and show the rows in the chat and the table."""
            if not label or label not in (executable or {}):
                raise gr.Error("Choose a SUCCESS or PARTIAL result to execute.")
            history = list(history or []) + [
                {"role": "user", "content": f"**Execute in Fabric:** {label}"},
                {"role": "assistant", "content": "_Executing on Fabric..._"},
            ]
            yield history, gr.update(), "Executing on Fabric..."
            res = execute_sql(executable[label], ctx.settings)
            history[-1] = execution_reply(label, res)
            table = (
                gr.update(value=pd.DataFrame(res.rows, columns=res.columns), visible=True)
                if res.ok and res.columns
                else gr.update(visible=False)
            )
            status = f"Fabric: {len(res.rows)} row(s) in {res.elapsed_s}s" if res.ok else f"Fabric: failed ({res.error})"
            yield history, table, status

        exec_btn.click(do_execute, [exec_choice, exec_state, chatbot], [chatbot, exec_df, run_status], api_name="execute")

        def on_select(results: list[RunResult], evt: gr.SelectData):
            row = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
            if not results or row is None or row >= len(results):
                return gr.update(), gr.update(), gr.update(), gr.update()
            return detail_view(results[row])

        results_df.select(on_select, [results_state], [d_prompt, d_sql, d_checks, d_gaps])

        def do_export(results: list[RunResult]):
            if not results:
                raise gr.Error("Nothing to export. Run some prompts first.")
            stamp = _stamp()
            out = ctx.settings.path(ctx.settings.results_dir)
            return [str(save_results_csv(results, out, stamp)), str(save_results_json(results, out, stamp))]

        export_btn.click(do_export, [results_state], [export_files])

        def after_change(msg: str):
            return (
                msg,
                ctx.header_markdown(),
                ctx.version_markdown(),
                gr.update(choices=ctx.store.list_versions(), value=ctx.store.active_file()),
                ctx.store.read_text(),
            )

        change_outputs = [upload_msg, version_md, onto_version_md, versions, viewer]

        def do_upload(path: str | None):
            if not path:
                return after_change("Choose a .yml / .yaml file first.")
            result = ctx.store.upload(path)
            if not result.ok:
                errs = "\n".join(f"- {e}" for e in result.errors[:50])
                return after_change(f"**Upload rejected. The active ontology was not changed.**\n\n{errs}")
            return after_change(
                f"**Activated `{result.file_name}`.** It is now active for every user of this app; their next run uses it.\n\n**Changes vs previous version:**\n{result.diff_markdown}"
            )

        def do_activate(name: str | None):
            if not name:
                return after_change("Select a version.")
            try:
                ctx.store.activate(name)
                return after_change(f"**Activated `{name}`.**")
            except OntologyError as exc:
                return after_change(f"**Could not activate `{name}`:** {exc}")

        upload_btn.click(do_upload, [upload], change_outputs)
        activate_btn.click(do_activate, [versions], change_outputs)
        refresh_btn.click(summary_tables, [results_state], [sum_head, sum_types, sum_concepts])

        # Component values above were captured when the app started. Refresh the
        # shared ontology info every time someone opens the URL, so each user sees
        # the version that is active now (another user may have uploaded one).
        def on_page_load():
            return ctx.header_markdown(), ctx.version_markdown(), gr.update(choices=ctx.store.list_versions(), value=ctx.store.active_file()), ctx.store.read_text()

        demo.load(on_page_load, None, [version_md, onto_version_md, versions, viewer])

    return demo
