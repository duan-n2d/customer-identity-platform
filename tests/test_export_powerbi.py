"""Power BI contract: distinct people and separately grounded source coverage."""

import json

import duckdb
import pyarrow.parquet as pq
import pytest

from cip.export_powerbi import PERSON_FILE, SOURCE_FILE, _publish, _write_snapshot, build_demo


def test_two_gold_grains(tmp_path):
    con = duckdb.connect()
    con.execute("""
        create schema gold;
        create table gold.int_record_person as
        select * from (values
            ('P1', 'crm', date '2026-01-01'),
            ('P1', 'crm', date '2026-02-01'),
            ('P2', 'crm', date '2026-01-01'),
            ('P2', 'web', date '2026-02-01'),
            ('P3', 'web', date '2026-03-01')
        ) t(person_id, source, event_date);
        create table gold.dim_customer_public as
        select person_id, 'unknown' age_band, count(distinct source) n_sources,
               count(*) n_records, count(distinct source)>1 is_multi_source,
               strftime(min(event_date), '%Y-%m') first_seen_month,
               'not-exported' primary_phone
        from gold.int_record_person group by person_id;
        create table gold.fct_identity_coverage as
        select * from (values ('crm', 3, 2, 1.0), ('web', 2, 2, 0.5))
        t(source, records, persons, share_linked);
    """)
    out = tmp_path / "day-00"
    result = _write_snapshot(con, out, 0, "fixture")
    assert result["enterprise_persons"] == 3
    assert result["multi_source_persons"] == 1
    assert result["multi_source_person_share"] == pytest.approx(1 / 3)
    assert result["source_coverage"] == [
        {"source": "crm", "records": 3, "persons": 2, "share_linked": 1.0},
        {"source": "web", "records": 2, "persons": 2, "share_linked": 0.5},
    ]
    assert pq.read_table(out / PERSON_FILE).column_names == [
        "person_id",
        "age_band",
        "n_sources",
        "n_records",
        "is_multi_source",
        "first_seen_month",
    ]
    assert pq.read_table(out / SOURCE_FILE).column_names == [
        "source",
        "records",
        "persons",
        "share_linked",
    ]
    assert json.loads((out / "manifest.json").read_text()) == result

    # A wrong coverage denominator must fail before writing.
    con.execute("update gold.fct_identity_coverage set share_linked=0.3333 where source='crm'")
    bad = tmp_path / "bad"
    with pytest.raises(ValueError, match="coverage"):
        _write_snapshot(con, bad, 1, "fixture")
    assert not bad.exists()

    # Person count drift must also fail before writing.
    con.execute("update gold.dim_customer_public set n_records=5 where person_id='P1'")
    with pytest.raises(ValueError, match="Person-level"):
        _write_snapshot(con, bad, 1, "fixture")
    assert not bad.exists()
    con.close()


def test_refuses_existing_export(tmp_path):
    (tmp_path / "sentinel").write_text("keep")
    with pytest.raises(FileExistsError):
        build_demo(tmp_path)
    assert (tmp_path / "sentinel").read_text() == "keep"


def test_publish_whole_directory(tmp_path):
    staged = tmp_path / "staged"
    for day in ("day-00", "day-01"):
        directory = staged / day
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text(day)
    output = tmp_path / "published"
    _publish(staged, output)
    assert not staged.exists()
    assert sorted(p.name for p in output.iterdir()) == ["day-00", "day-01"]


@pytest.mark.parametrize("existing", ["empty", "file", "populated"])
def test_publish_refuses_racing_target(tmp_path, existing):
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "complete").write_text("ours")
    target = tmp_path / "target"
    # Simulate a target appearing after the early preflight, before publication.
    if existing == "file":
        target.write_text("theirs")
    else:
        target.mkdir()
        if existing == "populated":
            (target / "sentinel").write_text("theirs")

    with pytest.raises(OSError):
        _publish(staged, target)

    assert (staged / "complete").read_text() == "ours"
    if existing == "file":
        assert target.read_text() == "theirs"
    elif existing == "populated":
        assert (target / "sentinel").read_text() == "theirs"
    else:
        assert list(target.iterdir()) == []
