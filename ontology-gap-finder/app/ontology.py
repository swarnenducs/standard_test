"""Load, validate, version and render the ontology.

Expected format (taken from the supplied Fabric Gold Layer ontology):

    ontology:
      name, version, ...
      entities:       [{name, table_name, entity_type, description, primary_key,
                        default_filter?, synonyms?, attributes: [{name, column, type, synonyms?}]}]
      relationships:  [{name, source_entity, target_entity, relationship_type,
                        join_condition | join_conditions, filter?}]
      metrics:        [{name, formula?, filter?, description?, ...}]
      optional: condition_types, canonical_join_paths, curated_views (dict of
                group -> [{view, purpose}]), stored_procedures, semantic_rules,
                ambiguity_resolution, natural_language_examples,
                documented_gaps_and_cautions
"""

from __future__ import annotations

import json
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

ROOT_KEY = "ontology"
REQUIRED_KEYS = ["name", "version", "entities", "relationships", "metrics"]
ACTIVE_MARKER = "active.json"


class OntologyError(ValueError):
    """Raised when an ontology file cannot be parsed or fails validation."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# ===================================================================== parsing
def validate_structure(data: Any) -> list[str]:
    """Return a list of structural problems (empty list = valid)."""
    if not isinstance(data, dict) or ROOT_KEY not in data:
        return [f"Top-level key '{ROOT_KEY}:' is missing."]
    onto = data[ROOT_KEY]
    if not isinstance(onto, dict):
        return [f"'{ROOT_KEY}' must be a mapping."]

    errors = [f"Required key '{ROOT_KEY}.{k}' is missing." for k in REQUIRED_KEYS if k not in onto]
    if errors:
        return errors

    for key in ("entities", "relationships", "metrics"):
        if not isinstance(onto[key], list) or not onto[key]:
            errors.append(f"'{key}' must be a non-empty list.")
    if errors:
        return errors

    entity_names: set[str] = set()
    for i, ent in enumerate(onto["entities"]):
        label = f"entities[{i}]"
        if not isinstance(ent, dict):
            errors.append(f"{label} must be a mapping.")
            continue
        for k in ("name", "table_name", "attributes"):
            if k not in ent:
                errors.append(f"{label} ({ent.get('name', '?')}) is missing '{k}'.")
        if ent.get("name") in entity_names:
            errors.append(f"Duplicate entity name '{ent.get('name')}'.")
        entity_names.add(ent.get("name"))
        attrs = ent.get("attributes") or []
        if not isinstance(attrs, list):
            errors.append(f"{label}.attributes must be a list.")
            continue
        for j, attr in enumerate(attrs):
            if not isinstance(attr, dict) or "column" not in attr:
                errors.append(f"{label}.attributes[{j}] is missing 'column'.")

    for i, rel in enumerate(onto["relationships"]):
        label = f"relationships[{i}]"
        if not isinstance(rel, dict):
            errors.append(f"{label} must be a mapping.")
            continue
        for k in ("name", "source_entity", "target_entity"):
            if k not in rel:
                errors.append(f"{label} ({rel.get('name', '?')}) is missing '{k}'.")
        if "join_condition" not in rel and "join_conditions" not in rel:
            errors.append(f"{label} ({rel.get('name', '?')}) has no join_condition(s).")
        for side in ("source_entity", "target_entity"):
            if side in rel and rel[side] not in entity_names:
                errors.append(f"{label} ({rel.get('name')}) {side} '{rel[side]}' is not a defined entity.")

    for i, met in enumerate(onto["metrics"]):
        if not isinstance(met, dict) or "name" not in met:
            errors.append(f"metrics[{i}] is missing 'name'.")
    return errors


def parse_ontology(text: str) -> dict[str, Any]:
    """Parse YAML text and validate its structure. Raises OntologyError."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise OntologyError([f"YAML parse error: {exc}"]) from exc
    errors = validate_structure(data)
    if errors:
        raise OntologyError(errors)
    return data


def load_ontology_file(path: Path) -> dict[str, Any]:
    """Read and validate an ontology file from disk."""
    return parse_ontology(Path(path).read_text(encoding="utf-8"))


# =================================================================== rendering
def _join_text(rel: dict[str, Any]) -> str:
    conds = rel.get("join_conditions") or [rel.get("join_condition", "")]
    return " AND ".join(str(c) for c in conds if c)


def _fmt_attr(attr: dict[str, Any]) -> str:
    col = attr["column"]
    parts = [f"{col} {attr.get('type', '')}".strip()]
    extras = []
    if attr.get("name") and attr["name"].lower() != str(col).lower():
        extras.append(attr["name"])
    if attr.get("description"):
        extras.append(attr["description"])
    if attr.get("synonyms"):
        extras.append("syn: " + ", ".join(attr["synonyms"]))
    if extras:
        parts.append("(" + "; ".join(extras) + ")")
    return " ".join(parts)


def _compact(value: Any) -> str:
    """One-line rendering of a small YAML value."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render_context(data: dict[str, Any]) -> str:
    """Render the ontology as compact text for the LLM prompt."""
    o = data[ROOT_KEY]
    out: list[str] = [f"ONTOLOGY: {o['name']} (version {o['version']})"]
    if o.get("domain"):
        out.append(f"Domain: {o['domain']}")

    out.append("\n## ENTITIES  (Entity = physical_table [type] | columns: COLUMN type (logical name; synonyms))")
    for e in o["entities"]:
        head = f"- {e['name']} = {e['table_name']} [{e.get('entity_type', '')}]"
        if e.get("description"):
            head += f" — {e['description']}"
        out.append(head)
        meta = []
        for key in ("primary_key", "business_key", "grain", "default_filter"):
            if e.get(key) not in (None, ""):
                meta.append(f"{key}: {_compact(e[key])}")
        if e.get("synonyms"):
            meta.append("synonyms: " + ", ".join(e["synonyms"]))
        if meta:
            out.append("  " + " | ".join(meta))
        out.append("  columns: " + ", ".join(_fmt_attr(a) for a in e.get("attributes", [])))

    out.append("\n## RELATIONSHIPS  (only these joins are allowed)")
    for r in o["relationships"]:
        line = (
            f"- {r['name']}: {r['source_entity']} -> {r['target_entity']} "
            f"({r.get('relationship_type', '')}) ON {_join_text(r)}"
        )
        if r.get("filter"):
            line += f" | filter: {r['filter']}"
        out.append(line)

    if o.get("canonical_join_paths"):
        out.append("\n## CANONICAL JOIN PATHS")
        for p in o["canonical_join_paths"]:
            rest = {k: v for k, v in p.items() if k not in ("name", "path")}
            out.append(f"- {p.get('name')}: {' ; '.join(p.get('path', []))}" + (f" | {_compact(rest)}" if rest else ""))

    if o.get("condition_types"):
        out.append("\n## CONDITION TYPE CODES")
        for c in o["condition_types"]:
            out.append(f"- {_compact(c)}")

    out.append("\n## METRICS")
    for m in o["metrics"]:
        rest = {k: v for k, v in m.items() if k != "name"}
        out.append(f"- {m['name']}: {_compact(rest)}")

    views = o.get("curated_views")
    if views:
        out.append("\n## CURATED VIEWS  (usable as whole objects; their columns are NOT documented)")
        groups = views.items() if isinstance(views, dict) else [("views", views)]
        for group, items in groups:
            for v in items or []:
                out.append(f"- [{group}] {v.get('view')}: {v.get('purpose', '')}")

    if o.get("stored_procedures"):
        out.append("\n## STORED PROCEDURES  (parameters NOT documented)")
        for p in o["stored_procedures"]:
            out.append(f"- {p.get('procedure')}: {p.get('purpose', '')}")

    if o.get("semantic_rules"):
        out.append("\n## SEMANTIC RULES")
        for r in o["semantic_rules"]:
            out.append(f"- {r.get('id', '')}: {r.get('rule', _compact(r))}")

    if o.get("ambiguity_resolution"):
        out.append("\n## AMBIGUITY RESOLUTION")
        for term, spec in o["ambiguity_resolution"].items():
            out.append(f"- {term}: {_compact(spec)}")

    if o.get("natural_language_examples"):
        out.append("\n## EXAMPLES")
        for ex in o["natural_language_examples"]:
            out.append(f"- Q: {ex.get('question')} => {_compact(ex.get('mapping'))}")

    if o.get("documented_gaps_and_cautions"):
        out.append("\n## KNOWN GAPS AND CAUTIONS")
        for g in o["documented_gaps_and_cautions"]:
            out.append(f"- {g}")
    return "\n".join(out)


# ==================================================================== catalog
def _norm(name: str) -> str:
    return name.replace("[", "").replace("]", "").strip().lower()


@dataclass
class Catalog:
    """Physical objects documented in the ontology, for deterministic checks.

    tables: full lower-case name (e.g. 'dbo.fact_claims') -> set of lower-case columns.
    opaque: documented views/procedures whose columns are not documented.
    """

    tables: dict[str, set[str]] = field(default_factory=dict)
    opaque: set[str] = field(default_factory=set)

    def resolve(self, name: str) -> str | None:
        """Map a (possibly unqualified) object name to its catalog key, if documented."""
        n = _norm(name)
        if n in self.tables or n in self.opaque:
            return n
        bare = n.split(".")[-1]
        matches = [k for k in (*self.tables, *self.opaque) if k.split(".")[-1] == bare]
        return matches[0] if len(matches) == 1 else None


def build_catalog(data: dict[str, Any]) -> Catalog:
    """Build the object catalog used by the static SQL check."""
    o = data[ROOT_KEY]
    cat = Catalog()
    for e in o["entities"]:
        cat.tables[_norm(e["table_name"])] = {_norm(str(a["column"])) for a in e.get("attributes", [])}
    views = o.get("curated_views") or {}
    groups = views.values() if isinstance(views, dict) else [views]
    for items in groups:
        for v in items or []:
            if v.get("view"):
                cat.opaque.add(_norm(v["view"]))
    for p in o.get("stored_procedures") or []:
        if p.get("procedure"):
            cat.opaque.add(_norm(p["procedure"]))
    return cat


# ======================================================================= diff
def _summary_sets(data: dict[str, Any]) -> dict[str, set[str]]:
    o = data[ROOT_KEY]
    return {
        "entities": {e["name"] for e in o["entities"]},
        "columns": {f"{e['name']}.{a['column']}" for e in o["entities"] for a in e.get("attributes", [])},
        "relationships": {r["name"] for r in o["relationships"]},
        "metrics": {m["name"] for m in o["metrics"]},
    }


def diff_ontologies(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, dict[str, list[str]]]:
    """Return {'entities': {'added': [...], 'removed': [...]}, 'columns': ..., ...}."""
    new_s = _summary_sets(new)
    old_s = _summary_sets(old) if old else {k: set() for k in new_s}
    return {
        k: {"added": sorted(new_s[k] - old_s[k]), "removed": sorted(old_s[k] - new_s[k])}
        for k in new_s
    }


def format_diff(diff: dict[str, dict[str, list[str]]], max_items: int = 15) -> str:
    """Markdown summary of a diff."""
    lines = []
    for kind, change in diff.items():
        for verb in ("added", "removed"):
            items = change[verb]
            if items:
                shown = ", ".join(items[:max_items]) + (f" … (+{len(items) - max_items})" if len(items) > max_items else "")
                lines.append(f"- **{kind} {verb} ({len(items)})**: {shown}")
    return "\n".join(lines) or "- No structural changes (entities, columns, relationships, metrics)."


# ====================================================================== store
@dataclass
class LoadedOntology:
    """An active ontology, parsed once and cached."""

    file_name: str
    activated_at: str
    data: dict[str, Any]
    context: str
    catalog: Catalog

    @property
    def version_label(self) -> str:
        o = self.data[ROOT_KEY]
        return f"{self.file_name} (ontology v{o.get('version')}, activated {self.activated_at})"


class PinnedOntology:
    """Store-like wrapper that always returns one snapshot.

    Used for a batch run, so an upload by another user mid-run does not mix
    ontology versions within that batch.
    """

    def __init__(self, snapshot: LoadedOntology):
        self._snapshot = snapshot

    def get_active(self) -> LoadedOntology:
        return self._snapshot


@dataclass
class UploadResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    file_name: str | None = None
    diff_markdown: str = ""


class OntologyStore:
    """Versioned ontology files in a directory, with one marked active.

    Files are saved as ontology_<timestamp>.yml; the active one is recorded in
    active.json. The parsed active ontology is cached until activation changes.
    """

    def __init__(self, directory: Path, default_file: Path | None = None):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._cache: LoadedOntology | None = None
        if default_file is not None and not self.list_versions():
            load_ontology_file(default_file)  # refuse to bootstrap from an invalid file
            name = self._new_name()
            shutil.copyfile(default_file, self.dir / name)
            self.activate(name)

    # ---- versions
    @staticmethod
    def _timestamp() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S")

    def _new_name(self) -> str:
        base = f"ontology_{self._timestamp()}"
        name, i = f"{base}.yml", 1
        while (self.dir / name).exists():
            name, i = f"{base}_{i}.yml", i + 1
        return name

    def list_versions(self) -> list[str]:
        """Version file names, newest first."""
        return sorted((p.name for p in self.dir.glob("ontology_*.y*ml")), reverse=True)

    def _marker(self) -> dict[str, str] | None:
        path = self.dir / ACTIVE_MARKER
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def active_file(self) -> str | None:
        m = self._marker()
        return m["file"] if m else None

    def activate(self, file_name: str) -> LoadedOntology:
        """Mark an existing version active (validates it first) and reset the cache."""
        path = self.dir / file_name
        if not path.exists():
            raise OntologyError([f"Version '{file_name}' does not exist."])
        load_ontology_file(path)
        marker = {"file": file_name, "activated_at": datetime.now().isoformat(timespec="seconds")}
        with self._lock:
            (self.dir / ACTIVE_MARKER).write_text(json.dumps(marker), encoding="utf-8")
            self._cache = None
        return self.get_active()

    # ---- access
    def get_active(self) -> LoadedOntology:
        """Return the cached active ontology, parsing it only when needed."""
        with self._lock:
            if self._cache is None:
                marker = self._marker()
                if not marker:
                    raise OntologyError(["No active ontology. Upload one in the Ontology tab."])
                data = load_ontology_file(self.dir / marker["file"])
                self._cache = LoadedOntology(
                    file_name=marker["file"],
                    activated_at=marker["activated_at"],
                    data=data,
                    context=render_context(data),
                    catalog=build_catalog(data),
                )
            return self._cache

    def read_text(self, file_name: str | None = None) -> str:
        name = file_name or self.active_file()
        return (self.dir / name).read_text(encoding="utf-8") if name else ""

    # ---- upload
    def upload(self, source: Path) -> UploadResult:
        """Validate an uploaded file; only if valid, save it as a new version and activate it."""
        source = Path(source)
        if source.suffix.lower() not in (".yml", ".yaml"):
            return UploadResult(ok=False, errors=["Only .yml / .yaml files are accepted."])
        try:
            new_data = load_ontology_file(source)
        except OntologyError as exc:
            return UploadResult(ok=False, errors=exc.errors)
        except UnicodeDecodeError:
            return UploadResult(ok=False, errors=["File is not UTF-8 text."])

        try:
            old_data = self.get_active().data
        except OntologyError:
            old_data = None
        name = self._new_name()
        shutil.copyfile(source, self.dir / name)
        self.activate(name)
        return UploadResult(ok=True, file_name=name, diff_markdown=format_diff(diff_ontologies(old_data, new_data)))
