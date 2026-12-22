"""Export the gold layer to Delta Lake tables, ready to register in Unity Catalog on Databricks.

Privacy by default: the **analytics** export contains only tables with no direct identifiers.
The tables that hold phone, email, name and date of birth (``dim_customer``, the lineage bridge)
are exported only when the caller asks for them with ``include_pii=True``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

from cip.config import Settings
from cip.warehouse import Warehouse

ANALYTICS_TABLES = {
    "dim_customer_public": ("gold", None),
    "fct_identity_coverage": ("gold", None),
    "person_id_events": ("resolve", None),
    "person_registry": ("resolve", None),
}
PII_TABLES = {
    "dim_customer": ("gold", None),
    "bridge_person_record": ("gold", ["source"]),
}
MANIFEST = "_manifest.json"


class DeltaLayoutError(ValueError):
    """The export directory does not match the selected table inventory."""


def _check_layout(out: Path, tables: set[str], *, complete: bool) -> None:
    if out.is_symlink() or not out.is_dir():
        raise DeltaLayoutError("Delta output must be a directory, not a symlink.")
    expected = tables | {MANIFEST}
    entries = {path.name: path for path in out.iterdir()}
    extra = entries.keys() - expected
    if extra:
        raise DeltaLayoutError(
            f"Unexpected entries in Delta output: {', '.join(sorted(extra))}. "
            "Choose a fresh directory with --output-dir; existing data was not removed."
        )
    missing = expected - entries.keys()
    if complete and missing:
        raise DeltaLayoutError(f"Missing Delta output entries: {', '.join(sorted(missing))}.")
    for name, path in entries.items():
        kind_ok = path.is_file() if name == MANIFEST else path.is_dir()
        if path.is_symlink() or not kind_ok:
            raise DeltaLayoutError(f"Unexpected entry type in Delta output: {name}.")


def export(
    settings: Settings, *, include_pii: bool = False, output_dir: Path | None = None
) -> dict[str, int]:
    """Write each table as a Delta table under ``data/delta``; returns {table: rows}."""
    tables = {**ANALYTICS_TABLES, **(PII_TABLES if include_pii else {})}
    out = settings.delta_dir if output_dir is None else output_dir
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise DeltaLayoutError("Delta output must be a directory, not a symlink.")
    out.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    with Warehouse(settings, read_only=True) as wh:
        present = {name for name, (schema, _) in tables.items() if wh.table_exists(schema, name)}
        _check_layout(out, present, complete=False)
        for name, (schema, partition_by) in tables.items():
            if name not in present:
                continue
            frame = wh.df(f"SELECT * FROM {schema}.{name}")
            write_deltalake(
                out / name,
                pa.Table.from_pandas(frame, preserve_index=False),
                mode="overwrite",
                partition_by=partition_by,
            )
            counts[name] = len(frame)
    (out / MANIFEST).write_text(
        json.dumps({"include_pii": include_pii, "rows": counts}, indent=2), encoding="utf-8"
    )
    return counts


def verify(settings: Settings, *, output_dir: Path | None = None) -> dict[str, tuple[int, int]]:
    """Check the top-level inventory and compare Delta snapshots to manifest counts."""
    out = settings.delta_dir if output_dir is None else output_dir
    path = out / MANIFEST
    if out.is_symlink() or path.is_symlink() or not path.is_file():
        raise DeltaLayoutError("Delta output requires a regular _manifest.json file.")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DeltaLayoutError("Invalid Delta export manifest.") from exc
    if not isinstance(manifest, dict):
        raise DeltaLayoutError("Invalid Delta export manifest.")
    include_pii = manifest.get("include_pii")
    rows = manifest.get("rows")
    if type(include_pii) is not bool or not isinstance(rows, dict):
        raise DeltaLayoutError("Invalid Delta export manifest.")
    allowed = ANALYTICS_TABLES.keys() | (PII_TABLES.keys() if include_pii else set())
    invalid = rows.keys() - allowed
    if invalid:
        raise DeltaLayoutError(
            f"Tables not allowed by Delta export mode: {', '.join(sorted(invalid))}."
        )
    if any(type(count) is not int or count < 0 for count in rows.values()):
        raise DeltaLayoutError("Invalid row count in Delta export manifest.")
    _check_layout(out, set(rows), complete=True)
    result: dict[str, tuple[int, int]] = {}
    for name, count in rows.items():
        table = DeltaTable(str(out / name))
        result[name] = (count, table.to_pyarrow_table().num_rows)
    return result
