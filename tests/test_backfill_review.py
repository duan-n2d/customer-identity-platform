"""Regression cases for the advisory CI manifest comparison."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def review():
    path = Path(__file__).resolve().parents[1] / ".github" / "backfill_review.py"
    spec = importlib.util.spec_from_file_location("cip_backfill_review", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest(schema):
    return {
        "metadata": {"dbt_schema_version": schema, "project_name": "cip", "adapter_type": "duckdb"},
        "nodes": {},
        "sources": {},
        "macros": {},
    }


@pytest.mark.parametrize(
    ("setting", "old_value", "new_value"),
    [
        ("column_types", {"trust": "integer"}, {"trust": "bigint"}),
        ("delimiter", ",", "|"),
        ("quote_columns", False, True),
    ],
)
def test_seed_config_change_flags_seed_and_downstream(review, setting, old_value, new_value):
    seed = "seed.cip.source_trust"
    consumer = "model.cip.consumer"
    independent = "model.cip.independent"

    def make_manifest(value):
        data = manifest(review.SCHEMA)
        for uid in (seed, consumer, independent):
            kind = uid.split(".")[0]
            data["nodes"][uid] = {
                "unique_id": uid,
                "resource_type": kind,
                "config": {"materialized": "seed" if kind == "seed" else "table"},
                "depends_on": {"nodes": [seed] if uid == consumer else []},
                "columns": {},
                "checksum": {"name": "sha256", "checksum": "same-seed-bytes"},
            }
        data["nodes"][seed]["config"][setting] = value
        return review.validate(data)

    assert review.plan(make_manifest(old_value), make_manifest(old_value))["steps"] == []
    steps = review.plan(make_manifest(old_value), make_manifest(new_value))["steps"]
    assert [step["id"] for step in steps] == [seed, consumer]
    assert steps[0]["change"]["reasons"] == ["seed_config"]
    assert steps[0]["action"] == "review_input"
    assert steps[1]["action"] == "review_rebuild"
    assert steps[1]["changed_upstream"] == [seed]


def test_same_path_is_not_a_successful_noop(review, tmp_path):
    baseline = tmp_path / "manifest.json"
    baseline.write_text(json.dumps(manifest(review.SCHEMA)), encoding="utf-8")
    with pytest.raises(review.ReviewUnavailable, match="same manifest file"):
        review.load_pair(baseline, baseline)


def test_identical_bytes_are_a_valid_noop_if_artifacts_are_separate(review, tmp_path):
    baseline, candidate = tmp_path / "before.json", tmp_path / "after.json"
    for artifact in (baseline, candidate):
        artifact.write_text(json.dumps(manifest(review.SCHEMA)), encoding="utf-8")
    plan, (old_digest, new_digest) = review.load_pair(baseline, candidate)
    assert plan["steps"] == []
    assert old_digest == new_digest and len(old_digest) == 64


def test_incompatible_manifest_does_not_produce_plan(review, tmp_path):
    baseline, candidate = tmp_path / "before.json", tmp_path / "after.json"
    baseline.write_text(json.dumps(manifest("https://schemas.getdbt.com/dbt/manifest/v11.json")))
    candidate.write_text(json.dumps(manifest(review.SCHEMA)), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest schema v12"):
        review.load_pair(baseline, candidate)


def test_missing_baseline_reports_unavailable_not_empty_plan(review, tmp_path, monkeypatch, capsys):
    def missing(*args):
        raise review.ReviewUnavailable("resolve PR merge base failed")

    monkeypatch.setattr(review, "parse_pair", missing)
    summary = tmp_path / "summary.md"
    assert review.main(["--base", "a" * 40, "--head", "b" * 40, "--summary", str(summary)]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "unavailable"
    assert "steps" not in payload
    assert "**Unavailable**" in summary.read_text(encoding="utf-8")


def test_project_vars_ignore_comments_and_key_order_but_detect_value_changes(review, tmp_path):
    path = tmp_path / "dbt_project.yml"
    path.write_text('vars:\n  as_of_date: "2026-06-01"\n  feature: true\n', encoding="utf-8")
    baseline = review.project_vars_signature(path)
    path.write_text(
        'vars:\n  feature: true # Comment\n  as_of_date: "2026-06-01"\n', encoding="utf-8"
    )
    assert review.project_vars_signature(path) == baseline
    path.write_text('vars:\n  feature: true\n  as_of_date: "2036-06-01"\n', encoding="utf-8")
    assert review.project_vars_signature(path) != baseline
    path.write_text('vars:\n  feature: 1\n  as_of_date: "2026-06-01"\n', encoding="utf-8")
    assert review.project_vars_signature(path) != baseline


def test_bad_project_vars_are_unavailable_without_echoing_input(review, tmp_path):
    path = tmp_path / "dbt_project.yml"
    path.write_text("vars: [private-value\n", encoding="utf-8")
    with pytest.raises(review.ReviewUnavailable, match="^could not compare dbt project vars$"):
        review.project_vars_signature(path)


def test_project_vars_warning_does_not_present_empty_plan_as_no_change(review):
    result = {
        "project": "cip",
        "adapter": "duckdb",
        "steps": [],
        "removed": [],
        "project_vars_changed": True,
        "note": review.NOTE,
    }
    summary = review.render(result)
    assert "Project vars changed" in summary
    assert "cannot attribute this impact" in summary
    assert "No supported definition changes detected" not in summary
