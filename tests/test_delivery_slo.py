import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from cip.delivery_slo import evaluate


def fixture():
    slots = [
        {
            "slot_id": str(i),
            "registered_at": "2026-12-31T00:00:00Z",
            "deadline": f"2027-01-0{i}T12:00:00Z",
            "required_sources": {"crm": f"crm-{i}", "pos": f"pos-{i}"},
        }
        for i in range(1, 6)
    ]

    def publication(i, at, sources=("crm", "pos"), reconciled=True, suffix="a"):
        return {
            "publication_id": f"{i}-{suffix}",
            "slot_id": str(i),
            "published_at": at,
            "observed_at": at,
            "reconciled": reconciled,
            "sources": [
                {
                    "source": s,
                    "watermark": f"{s}-{i}",
                    "row_count": 0 if s == "crm" else 12,
                    "received_at": at,
                    "delivery_kind": "explicit_empty" if s == "crm" else "rows",
                }
                for s in sources
            ],
        }

    return {
        "policy_version": "synthetic-v1",
        "as_of": "2027-01-06T00:00:00Z",
        "expected_slots": slots,
        "publications": [
            publication(1, "2027-01-01T11:30:00Z"),
            publication(2, "2027-01-02T12:00:00Z"),  # deadline inclusive
            publication(3, "2027-01-04T09:00:00Z"),  # late recovered
            publication(4, "2027-01-04T11:30:00Z", ("crm",)),
            publication(5, "2027-01-05T11:00:00Z"),
            publication(5, "2027-01-05T11:20:00Z", suffix="retry"),
            publication(4, "2027-01-05T09:00:00Z", suffix="late"),
        ],
    }


def test_due_slot_denominator_late_recovery_and_retry():
    report = evaluate(fixture())
    assert report["due_slots"] == 5
    assert report["on_time_publications"] == 4
    assert report["on_time_complete_reconciled"] == 3
    assert report["on_time_publication_rate"] == 0.8
    assert report["on_time_complete_reconciled_rate"] == 0.6
    rows = {r["slot_id"]: r for r in report["slots"]}
    assert rows["3"]["deadline_status"] == "missing"
    assert rows["3"]["recovered_late"] is True
    assert rows["4"]["deadline_status"] == "published_degraded"
    assert rows["4"]["recovered_late"] is True
    assert rows["5"]["first_complete_observed_at"] == "2027-01-05T11:00:00Z"


def test_future_slot_not_in_denominator_and_none_measured():
    payload = fixture()
    payload["as_of"] = "2027-01-01T11:45:00Z"
    report = evaluate(payload)
    assert report["due_slots"] == 0
    assert report["on_time_publication_rate"] is None
    assert report["on_time_complete_reconciled_rate"] is None


def test_wrong_watermark_and_failed_reconciliation_not_complete():
    payload = fixture()
    payload["publications"][0]["sources"][0]["watermark"] = "old"
    payload["publications"][1]["reconciled"] = False
    result = evaluate(payload)
    assert result["on_time_complete_reconciled"] == 1


def test_empty_source_requires_explicit_receipt_and_unscheduled_source_not_required():
    payload = fixture()
    payload["publications"][0]["sources"][0]["delivery_kind"] = "rows"
    with pytest.raises(ValueError, match="delivery_kind"):
        evaluate(payload)
    payload = fixture()
    payload["expected_slots"][3]["required_sources"] = {"crm": "crm-4"}
    assert evaluate(payload)["on_time_complete_reconciled"] == 4


def test_repeat_receipt_idempotent_but_conflicting_duplicate_rejected():
    payload = fixture()
    payload["publications"].append(deepcopy(payload["publications"][0]))
    assert evaluate(payload) == evaluate(fixture())
    payload["publications"][-1]["reconciled"] = False
    with pytest.raises(ValueError, match="publication_id"):
        evaluate(payload)
    payload["publications"][-1]["reconciled"] = 1
    with pytest.raises(ValueError, match="publication_id"):
        evaluate(payload)


@pytest.mark.parametrize("mutation", ["naive", "false_string", "duplicate_sources", "unknown_slot"])
def test_invalid_input_fails_closed(mutation):
    payload = fixture()
    first = payload["publications"][0]
    if mutation == "naive":
        first["published_at"] = "2027-01-01T11:00:00"
    elif mutation == "false_string":
        first["reconciled"] = "false"
    elif mutation == "duplicate_sources":
        first["sources"].append(first["sources"][0])
    else:
        first["slot_id"] = "unknown"
    with pytest.raises(ValueError):
        evaluate(payload)


def test_late_observation_cannot_backdate_success():
    payload = fixture()
    payload["publications"][0]["observed_at"] = "2027-01-01T13:00:00Z"
    result = evaluate(payload)
    assert result["on_time_complete_reconciled"] == 2
    assert result["slots"][0]["deadline_status"] == "missing"
    assert result["slots"][0]["recovered_late"] is True


def test_source_receipt_cannot_arrive_after_publication():
    payload = fixture()
    payload["publications"][0]["sources"][0]["received_at"] = "2027-01-01T13:00:00Z"
    with pytest.raises(ValueError, match="received_at"):
        evaluate(payload)


def test_expectation_must_exist_before_deadline():
    payload = fixture()
    payload["expected_slots"][0]["registered_at"] = "2027-01-02T12:00:00Z"
    with pytest.raises(ValueError, match="registered_at"):
        evaluate(payload)


def test_cli_actual_json_entrypoint(tmp_path):
    src_root = Path(__file__).resolve().parents[1] / "src"
    input_path = tmp_path / "receipt.json"
    input_path.write_text(json.dumps(fixture()), encoding="utf-8")
    cmd = [sys.executable, "-m", "cip.delivery_slo", str(input_path)]
    proc = subprocess.run(cmd, cwd=src_root, capture_output=True, text=True, check=True)
    assert json.loads(proc.stdout) == evaluate(fixture())


def test_recovery_is_not_visible_before_observation_cutoff():
    payload = fixture()
    payload["as_of"] = "2027-01-03T12:00:00Z"
    report = evaluate(payload)
    assert report["due_slots"] == 3
    row = report["slots"][2]
    assert row["deadline_status"] == "missing" and not row["recovered_late"]
    assert row["first_complete_observed_at"] is None
    after = evaluate(fixture())["slots"][2]
    assert after["deadline_status"] == "missing" and after["recovered_late"]


def test_checked_in_example_matches_regression_fixture():
    example = Path(__file__).resolve().parents[1] / "examples/delivery-slo/synthetic.json"
    assert json.loads(example.read_text(encoding="utf-8")) == fixture()
