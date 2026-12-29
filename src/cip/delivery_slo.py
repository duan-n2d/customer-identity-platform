"""Offline delivery SLI evaluator for explicitly supplied synthetic receipt manifests.

No production or pipeline side effects; supplied receipts are not authenticated.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _object(value: Any, field: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    return value


def _list(value: Any, field: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{field} must be an array")
    return value


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a nonempty string without outer whitespace")
    return value


def _instant(value: Any, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(_text(value, field))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO timestamp with explicit timezone") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(UTC)


def _fmt(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat().replace("+00:00", "Z")


def _unique_json(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def evaluate(payload: dict) -> dict:
    """Evaluate one frozen policy calendar against its observed publication receipts."""
    data = _object(payload, "manifest")
    policy_version = _text(data.get("policy_version"), "policy_version")
    as_of = _instant(data.get("as_of"), "as_of")
    slots: dict[str, tuple[datetime, datetime, dict[str, str]]] = {}
    for raw in _list(data.get("expected_slots"), "expected_slots"):
        row = _object(raw, "expected slot")
        slot_id = _text(row.get("slot_id"), "slot_id")
        if slot_id in slots:
            raise ValueError("duplicate expected slot_id")
        registered = _instant(row.get("registered_at"), "registered_at")
        deadline = _instant(row.get("deadline"), "deadline")
        if registered >= deadline:
            raise ValueError("registered_at must precede deadline")
        required = _object(row.get("required_sources"), "required_sources")
        if not required:
            raise ValueError("expected slot requires at least one source")
        sources = {_text(key, "source"): _text(v, "watermark") for key, v in required.items()}
        slots[slot_id] = (registered, deadline, sources)

    seen: dict[str, str] = {}
    observations: dict[str, list[tuple[datetime, bool]]] = {key: [] for key in slots}
    for raw in _list(data.get("publications"), "publications"):
        row = _object(raw, "publication")
        identity = _text(row.get("publication_id"), "publication_id")
        canonical = json.dumps(row, sort_keys=True, allow_nan=False)
        if identity in seen:
            if canonical != seen[identity]:
                raise ValueError("conflicting duplicate publication_id")
            continue
        seen[identity] = canonical
        slot_id = _text(row.get("slot_id"), "slot_id")
        if slot_id not in slots:
            raise ValueError("publication references unknown slot_id")
        registered, _, expected = slots[slot_id]
        published = _instant(row.get("published_at"), "published_at")
        observed = _instant(row.get("observed_at"), "observed_at")
        if not registered <= published <= observed:
            raise ValueError("published_at must follow registration and precede observation")
        reconciled = row.get("reconciled")
        if type(reconciled) is not bool:
            raise ValueError("reconciled must be a boolean")
        received = {}
        for raw_source in _list(row.get("sources"), "sources"):
            receipt = _object(raw_source, "source receipt")
            source = _text(receipt.get("source"), "source")
            if source in received:
                raise ValueError("duplicate source receipt")
            watermark = _text(receipt.get("watermark"), "watermark")
            received_at = _instant(receipt.get("received_at"), "received_at")
            if not registered <= received_at <= published:
                raise ValueError("received_at must follow expectation and precede publication")
            count = receipt.get("row_count")
            if type(count) is not int or count < 0:
                raise ValueError("row_count must be a nonnegative integer")
            kind = receipt.get("delivery_kind")
            if kind != ("explicit_empty" if count == 0 else "rows"):
                raise ValueError(
                    "delivery_kind must attest explicit empty or positive row delivery"
                )
            received[source] = watermark
        qualifies = reconciled and all(
            received.get(key) == value for key, value in expected.items()
        )
        if observed <= as_of:
            observations[slot_id].append((observed, qualifies))

    rows = []
    for slot_id, (_, deadline, _) in sorted(slots.items()):
        observations_for_slot = sorted(observations[slot_id])
        first_published = min((at for at, _ in observations_for_slot), default=None)
        first_complete = min((at for at, good in observations_for_slot if good), default=None)
        due = deadline <= as_of
        on_time = first_published is not None and first_published <= deadline
        complete = first_complete is not None and first_complete <= deadline
        status = "pending"
        if due:
            status = (
                "complete_reconciled"
                if complete
                else "published_degraded"
                if on_time
                else "missing"
            )
        rows.append(
            {
                "slot_id": slot_id,
                "deadline": _fmt(deadline),
                "due": due,
                "deadline_status": status,
                "first_publication_observed_at": _fmt(first_published),
                "first_complete_observed_at": _fmt(first_complete),
                "recovered_late": bool(
                    due and first_complete is not None and first_complete > deadline
                ),
            }
        )

    due_count = sum(row["due"] for row in rows)
    on_time_count = sum(
        row["deadline_status"] in {"complete_reconciled", "published_degraded"} for row in rows
    )
    complete_count = sum(row["deadline_status"] == "complete_reconciled" for row in rows)
    return {
        "policy_version": policy_version,
        "as_of": _fmt(as_of),
        "due_slots": due_count,
        "on_time_publications": on_time_count,
        "on_time_complete_reconciled": complete_count,
        "on_time_publication_rate": on_time_count / due_count if due_count else None,
        "on_time_complete_reconciled_rate": complete_count / due_count if due_count else None,
        "slots": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    try:
        payload = json.loads(
            args.manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique_json
        )
        result = evaluate(payload)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
