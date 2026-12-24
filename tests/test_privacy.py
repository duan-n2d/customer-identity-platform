"""Privacy regression against real DuckDB tables without a dbt build."""

import pytest
from fastapi.testclient import TestClient

from cip import privacy
from cip.api.app import create_app
from cip.cli import main
from cip.config import Settings
from cip.warehouse import Warehouse


def _warehouse_fixture(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    with Warehouse(cfg) as wh:
        wh.con.execute(
            "CREATE TABLE resolve.person_registry AS SELECT * FROM "
            "(VALUES ('P1', 'active', NULL::VARCHAR), ('P2', 'active', NULL)) "
            "AS t(person_id, status, merged_into)"
        )
        wh.con.execute(
            "CREATE TABLE resolve.person_map AS SELECT * FROM "
            "(VALUES ('P1', 'crm:1'), ('P2', 'crm:2')) AS t(person_id, record_key)"
        )
        wh.con.execute(
            "CREATE TABLE resolve.record_clusters AS SELECT record_key FROM resolve.person_map"
        )
        wh.con.execute(
            "CREATE TABLE raw.crm AS SELECT * FROM (VALUES ('1'), ('2')) AS t(contact_id)"
        )
        wh.con.execute(
            "CREATE TABLE stg.records AS SELECT * FROM "
            "(VALUES ('crm:1', 'crm', '1', 'one@example.test', NULL::VARCHAR, 'one'), "
            "('crm:2', 'crm', '2', 'two@example.test', NULL, 'two')) "
            "AS t(record_key, source, source_record_id, email_norm, phone_e164, name_key)"
        )
        for table in ("dim_customer", "dim_customer_public", "bridge_person_record"):
            wh.con.execute(
                f"CREATE TABLE gold.{table} AS SELECT person_id FROM resolve.person_registry"
            )

    return cfg


def test_erasure_removes_public_customer_mart(tmp_path):
    cfg = _warehouse_fixture(tmp_path)
    before = privacy.verify_erasure(cfg, "P1", ["crm:1"])
    assert before.get("gold.dim_customer_public") == 1
    summary = privacy.erase_person(cfg, "P1")
    assert summary["found"] and summary["erased_records"] == 1
    after = privacy.verify_erasure(
        cfg, "P1", summary["record_keys"], affected_person_ids=summary["affected_person_ids"]
    )
    assert after.get("gold.dim_customer_public") == 0
    assert all(value == 0 for value in after.values())
    with Warehouse(cfg, read_only=True) as wh:
        assert wh.con.execute("SELECT person_id FROM gold.dim_customer_public").fetchall() == [
            ("P2",)
        ]


@pytest.mark.parametrize("entrypoint", ["api", "cli"])
def test_verification_detects_alias_residue_after_registry_links_are_cleared(
    tmp_path, monkeypatch, capsys, entrypoint
):
    cfg = _warehouse_fixture(tmp_path)
    with Warehouse(cfg) as wh:
        wh.con.execute(
            "INSERT INTO resolve.person_registry VALUES "
            "('P0', 'merged', 'P1'), ('P_old', 'merged', 'P0')"
        )
        wh.con.execute("INSERT INTO gold.dim_customer_public VALUES ('P_old')")
    real_erase = privacy.erase_person

    def erase_with_late_residue(settings, person_id):
        summary = real_erase(settings, person_id)
        with Warehouse(settings) as wh:
            assert wh.con.execute(
                "SELECT count(*) FROM gold.dim_customer_public WHERE person_id = 'P_old'"
            ).fetchall() == [(0,)]
            # Synthetic fault between deletion and proof. The registry link is now
            # cleared, so recomputing the closure alone loses the historical ID.
            wh.con.execute("INSERT INTO gold.dim_customer_public VALUES ('P_old')")
        return summary

    monkeypatch.setattr(privacy, "erase_person", erase_with_late_residue)
    if entrypoint == "api":
        monkeypatch.setenv("CIP_ADMIN_KEY", "synthetic-admin-key")
        with TestClient(create_app(cfg)) as client:
            result = client.delete(
                "/v1/subjects/P1", headers={"X-Admin-Key": "synthetic-admin-key"}
            )
        assert result.status_code == 200
        assert result.json()["verified"] is False
        assert result.json()["residue"]["gold.dim_customer_public"] == 1
        assert "affected_person_ids" not in result.json()
    else:
        with pytest.raises(SystemExit) as stop:
            main(["--data-dir", str(tmp_path), "erase", "P1"])
        assert stop.value.code == 2
        assert "'gold.dim_customer_public': 1" in capsys.readouterr().out
