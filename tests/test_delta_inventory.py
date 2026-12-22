"""Exercise the export inventory against real DuckDB and Delta files."""

import json

import pytest

from cip import export_delta
from cip.cli import main
from cip.config import Settings
from cip.warehouse import Warehouse


@pytest.fixture
def settings(tmp_path):
    config = Settings(data_dir=tmp_path / "data")
    with Warehouse(config) as warehouse:
        warehouse.con.execute("CREATE TABLE gold.dim_customer_public AS SELECT 'P1' AS person_id")
        warehouse.con.execute(
            "CREATE TABLE gold.dim_customer AS SELECT 'P1' AS person_id, "
            "'fake@sample.test' AS email"
        )
        warehouse.con.execute(
            "CREATE TABLE gold.bridge_person_record AS SELECT 'P1' AS person_id, 'pos' AS source"
        )
    return config


def test_cli_rejects_reusing_restricted_output_and_can_export_elsewhere(settings, tmp_path, capsys):
    counts = export_delta.export(settings, include_pii=True)
    old_files = {
        p.relative_to(settings.delta_dir): p.read_bytes()
        for p in settings.delta_dir.rglob("*")
        if p.is_file()
    }
    manifest = settings.delta_dir / "_manifest.json"
    original_manifest = manifest.read_bytes()

    with pytest.raises(SystemExit) as stopped:
        main(["--data-dir", str(settings.data_dir), "export-delta"])
    assert stopped.value.code == 1
    assert "--output-dir" in capsys.readouterr().err
    assert manifest.read_bytes() == original_manifest
    assert {
        p.relative_to(settings.delta_dir): p.read_bytes()
        for p in settings.delta_dir.rglob("*")
        if p.is_file()
    } == old_files
    assert export_delta.verify(settings) == {name: (n, n) for name, n in counts.items()}

    clean = tmp_path / "analytics"
    for _ in range(2):
        with pytest.raises(SystemExit) as succeeded:
            main(["--data-dir", str(settings.data_dir), "export-delta", "--output-dir", str(clean)])
        assert succeeded.value.code == 0
    assert {p.name for p in clean.iterdir()} == {"_manifest.json", "dim_customer_public"}
    assert export_delta.verify(settings, output_dir=clean) == {"dim_customer_public": (1, 1)}
    assert manifest.read_bytes() == original_manifest


def test_verifier_rejects_old_mixed_layout(settings):
    counts = export_delta.export(settings, include_pii=True)
    manifest = settings.delta_dir / "_manifest.json"
    manifest.write_text(
        json.dumps(
            {"include_pii": False, "rows": {"dim_customer_public": counts["dim_customer_public"]}}
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="dim_customer"):
        export_delta.verify(settings)


def test_verifier_rejects_manifest_listing_a_restricted_table_in_analytics(settings):
    export_delta.export(settings, include_pii=True)
    manifest = settings.delta_dir / "_manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["include_pii"] = False
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="dim_customer"):
        export_delta.verify(settings)


def test_verifier_rejects_unlisted_file(settings):
    export_delta.export(settings)
    (settings.delta_dir / "old.csv").write_text("synthetic", encoding="utf-8")
    with pytest.raises(ValueError, match="old.csv"):
        export_delta.verify(settings)


def test_verifier_rejects_missing_table(settings):
    export_delta.export(settings)
    (settings.delta_dir / "dim_customer_public").rename(settings.data_dir / "old_table")
    with pytest.raises(ValueError, match="dim_customer_public"):
        export_delta.verify(settings)


def test_export_and_verify_reject_a_linked_table_directory(settings):
    export_delta.export(settings)
    table = settings.delta_dir / "dim_customer_public"
    moved = settings.data_dir / "original_table"
    table.rename(moved)
    try:
        table.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are not available")
    with pytest.raises(ValueError, match="entry type"):
        export_delta.export(settings)
    with pytest.raises(ValueError, match="entry type"):
        export_delta.verify(settings)
