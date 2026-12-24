"""Build two synthetic CIP snapshots and export only a minimal, BI-safe Gold projection."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import tempfile
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from cip import dbt_build
from cip.config import Settings
from cip.generator import WorldConfig, generate, write_landing
from cip.pipeline import run_day

PERSON_FILE = "dim_customer_public.parquet"
SOURCE_FILE = "fct_identity_coverage.parquet"

_PERSON_SQL = """
select cast(person_id as varchar) person_id, cast(age_band as varchar) age_band,
       cast(n_sources as bigint) n_sources, cast(n_records as bigint) n_records,
       cast(is_multi_source as boolean) is_multi_source,
       cast(first_seen_month as varchar) first_seen_month
from gold.dim_customer_public order by person_id
"""
_SOURCE_SQL = """
select cast(source as varchar) source, cast(records as bigint) records,
       cast(persons as bigint) persons, cast(share_linked as double) share_linked
from gold.fct_identity_coverage order by source
"""


def _arrow(con: duckdb.DuckDBPyConnection, sql: str) -> pa.Table:
    relation = con.sql(sql)
    if hasattr(relation, "to_arrow_table"):
        return relation.to_arrow_table()
    return relation.fetch_arrow_table()


def _write_snapshot(con: duckdb.DuckDBPyConnection, out: Path, day: int, fingerprint: str) -> dict:
    """Validate the two Gold grains against the resolved record view before writing."""
    people = _arrow(con, _PERSON_SQL)
    coverage = _arrow(con, _SOURCE_SQL)
    expected_people = con.execute("""
        select person_id, count(distinct source), count(*),
               strftime(min(event_date), '%Y-%m')
        from gold.int_record_person group by person_id order by person_id
    """).fetchall()
    actual_people = [
        (p["person_id"], p["n_sources"], p["n_records"], p["first_seen_month"])
        for p in people.to_pylist()
    ]
    if actual_people != expected_people or any(
        p["is_multi_source"] != (p["n_sources"] > 1) for p in people.to_pylist()
    ):
        raise ValueError("Person-level Gold counts or cohort do not reconcile")
    expected_coverage = con.execute("""
        select source, count(*), count(distinct person_id),
               round(sum(case when n > 1 then 1 else 0 end)::double / count(*), 4)
        from (
          select source, person_id, count(*) over(partition by person_id) as n
          from gold.int_record_person
        ) group by source order by source
    """).fetchall()
    actual_coverage = [
        (r["source"], r["records"], r["persons"], r["share_linked"]) for r in coverage.to_pylist()
    ]
    if actual_coverage != expected_coverage:
        raise ValueError("Source-level Gold coverage does not reconcile")
    n = people.num_rows
    multi = sum(p["is_multi_source"] for p in people.to_pylist())
    result = {
        "format_version": 1,
        "synthetic_only": True,
        "snapshot": f"day-{day:02d}",
        "generator_fingerprint": fingerprint,
        "enterprise_persons": n,
        "multi_source_persons": multi,
        "multi_source_person_share": multi / n if n else None,
        "source_coverage": coverage.to_pylist(),
    }
    out.mkdir()
    pq.write_table(people, out / PERSON_FILE)
    pq.write_table(coverage, out / SOURCE_FILE)
    (out / "manifest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def _publish(staged: Path, output: Path) -> None:
    """Publish an entire directory atomically, without replacing any existing target."""
    if os.name == "nt":
        # Windows rename fails if a target already exists (even an empty directory).
        staged.rename(output)
        return
    if sys.platform == "linux":
        # POSIX rename can replace an empty directory. Linux's explicit no-replace
        # flag closes that race, with no check-then-rename gap.
        libc = ctypes.CDLL(None, use_errno=True)
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise OSError("Atomic no-replace rename is unavailable on this Linux runtime")
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        rename.restype = ctypes.c_int
        at_fdcwd, rename_noreplace = -100, 1
        if (
            rename(at_fdcwd, os.fsencode(staged), at_fdcwd, os.fsencode(output), rename_noreplace)
            != 0
        ):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(output))
        return
    # Do not silently substitute a check-then-overwrite operation.
    raise OSError("Atomic no-replace publication is supported only on Windows and Linux")


def build_demo(output: Path) -> list[dict]:
    """Generate a fixed seed, process day 0 then day 1 and publish a fresh output directory."""
    output = output.parent.resolve() / output.name
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Refusing to overwrite an existing output: {output}")
    if not output.parent.is_dir():
        raise FileNotFoundError("Create the output parent directory first")
    with tempfile.TemporaryDirectory(prefix="cip_bi_", dir=output.parent) as temporary:
        root = Path(temporary)
        settings = Settings(
            data_dir=root / "warehouse",
            hub_min_records=8,
            hub_min_distinct_names=5,
            pii_key="",
        )
        cfg = WorldConfig(n_persons=700, seed=5, days=1)
        metadata = write_landing(generate(cfg), settings)
        staged = root / "exports"
        staged.mkdir()
        results = []
        for day in (0, 1):
            run_day(settings, day)
            if not dbt_build.build(settings):
                raise RuntimeError(f"dbt failed for synthetic day {day}")
            with duckdb.connect(str(settings.db_path), read_only=True) as con:
                results.append(
                    _write_snapshot(con, staged / f"day-{day:02d}", day, metadata["fingerprint"])
                )
        if results[0]["enterprise_persons"] == results[1]["enterprise_persons"]:
            raise RuntimeError("Refresh fixture must change enterprise person count")
        # Both snapshots become visible in one rename. A racing target wins unchanged.
        _publish(staged, output)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="A new, non-existing directory")
    args = parser.parse_args()
    for result in build_demo(args.output):
        print(json.dumps(result))


if __name__ == "__main__":
    main()
