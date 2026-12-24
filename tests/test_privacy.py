"""Privacy regression against real DuckDB tables without a dbt build."""

from cip import privacy
from cip.config import Settings
from cip.warehouse import Warehouse


def test_erasure_removes_public_customer_mart(tmp_path):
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

    before = privacy.verify_erasure(cfg, "P1", ["crm:1"])
    assert before.get("gold.dim_customer_public") == 1
    summary = privacy.erase_person(cfg, "P1")
    assert summary["found"] and summary["erased_records"] == 1
    after = privacy.verify_erasure(cfg, "P1", summary["record_keys"])
    assert after.get("gold.dim_customer_public") == 0
    assert all(value == 0 for value in after.values())
    with Warehouse(cfg, read_only=True) as wh:
        assert wh.con.execute("SELECT person_id FROM gold.dim_customer_public").fetchall() == [
            ("P2",)
        ]
