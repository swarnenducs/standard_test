from pathlib import Path

import pytest
import yaml

from app.ontology import (
    OntologyError,
    OntologyStore,
    build_catalog,
    load_ontology_file,
    parse_ontology,
    render_context,
)
from tests.conftest import ONTOLOGY_FILE


def _data():
    return load_ontology_file(ONTOLOGY_FILE)


def test_valid_file_loads():
    data = _data()
    assert data["ontology"]["entities"]
    assert data["ontology"]["relationships"]


def test_malformed_yaml_rejected():
    with pytest.raises(OntologyError) as exc:
        parse_ontology("ontology:\n  name: x\n  entities: [unclosed\n")
    assert "YAML parse error" in exc.value.errors[0]


@pytest.mark.parametrize("key", ["entities", "relationships", "metrics", "name"])
def test_missing_required_key_rejected(key):
    data = _data()
    del data["ontology"][key]
    with pytest.raises(OntologyError) as exc:
        parse_ontology(yaml.safe_dump(data))
    assert any(key in e for e in exc.value.errors)


def test_missing_root_key_rejected():
    with pytest.raises(OntologyError):
        parse_ontology("entities: []\n")


def test_relationship_to_unknown_entity_rejected():
    data = _data()
    data["ontology"]["relationships"][0]["target_entity"] = "NoSuchEntity"
    with pytest.raises(OntologyError):
        parse_ontology(yaml.safe_dump(data))


def test_context_contains_every_entity_and_relationship():
    data = _data()
    ctx = render_context(data)
    for e in data["ontology"]["entities"]:
        assert e["name"] in ctx
        assert e["table_name"] in ctx
        for a in e["attributes"]:
            assert a["column"] in ctx
    for r in data["ontology"]["relationships"]:
        assert r["name"] in ctx
    for m in data["ontology"]["metrics"]:
        assert m["name"] in ctx


def test_catalog_has_tables_and_views():
    cat = build_catalog(_data())
    assert "claim_sub_total_2" in cat.tables["dbo.fact_claims"]
    assert "dbo.vw_pricing_anomaly" in cat.opaque
    assert cat.resolve("[dbo].[fact_claims]") == "dbo.fact_claims"
    assert cat.resolve("dbo.mlflow_runs") is None


def test_store_bootstraps_and_caches(store: OntologyStore):
    a = store.get_active()
    assert store.get_active() is a  # cached, not re-parsed
    assert len(store.list_versions()) == 1


def test_invalid_upload_does_not_change_active(store: OntologyStore, tmp_path: Path):
    before = store.active_file()
    bad = tmp_path / "bad.yml"
    bad.write_text("ontology:\n  name: x\n", encoding="utf-8")
    result = store.upload(bad)
    assert not result.ok and result.errors
    assert store.active_file() == before
    assert len(store.list_versions()) == 1

    broken = tmp_path / "broken.yml"
    broken.write_text("ontology: [\n", encoding="utf-8")
    assert not store.upload(broken).ok
    wrong_ext = tmp_path / "x.txt"
    wrong_ext.write_text("ontology: {}", encoding="utf-8")
    assert not store.upload(wrong_ext).ok
    assert store.active_file() == before


def test_valid_upload_activates_and_diffs(store: OntologyStore, tmp_path: Path):
    data = _data()
    data["ontology"]["entities"].append(
        {"name": "MlModel", "table_name": "dbo.dim_ml_model", "attributes": [{"name": "model_id", "column": "MODEL_ID", "type": "varchar(50)"}]}
    )
    new = tmp_path / "new.yml"
    new.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    old_ctx = store.get_active().context
    result = store.upload(new)
    assert result.ok, result.errors
    assert store.active_file() == result.file_name
    assert "MlModel" in result.diff_markdown
    assert "dbo.dim_ml_model" in store.get_active().context
    assert store.get_active().context != old_ctx
    # switch back
    first = store.list_versions()[-1]
    store.activate(first)
    assert "dbo.dim_ml_model" not in store.get_active().context


def test_pinned_snapshot_ignores_later_upload(store: OntologyStore, tmp_path: Path):
    from app.ontology import PinnedOntology

    pinned = PinnedOntology(store.get_active())
    data = _data()
    data["ontology"]["entities"].append(
        {"name": "Extra", "table_name": "dbo.extra", "attributes": [{"name": "x", "column": "X", "type": "int"}]}
    )
    new = tmp_path / "new.yml"
    new.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    assert store.upload(new).ok
    assert "dbo.extra" in store.get_active().context
    assert "dbo.extra" not in pinned.get_active().context
