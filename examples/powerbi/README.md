# CIP Identity | Power BI Desktop
Local semantic model and report source for **synthetic-only** flat Gold exports. These are PBIP/PBIR/TMDL source files, not a published report or Power BI Service dashboard.

## Open and refresh
1. From the repository root, install the development dependencies and generate two validated
   synthetic export snapshots. For Windows PowerShell:

   ```powershell
   python -m pip install -e ".[dev]"
   New-Item -ItemType Directory -Force data | Out-Null
   python -m cip.export_powerbi --output data/powerbi
   # Choose new destination names if either directory already exists.
   if (Test-Path data/powerbi-workspace) { throw "Choose a new working directory" }
   Copy-Item -LiteralPath examples/powerbi -Destination data/powerbi-workspace -Recurse
   (Resolve-Path data/powerbi/day-00).Path
   (Resolve-Path data/powerbi/day-01).Path
   ```

   See [export contract](../../docs/powerbi-export.md). Each snapshot must contain
   `dim_customer_public.parquet`, `fct_identity_coverage.parquet` and `manifest.json`.
2. With Desktop closed, edit the ExportRoot expression in the **ignored working copy**
   `data/powerbi-workspace/CIP Identity.SemanticModel/definition/expressions.tmdl` to the
   absolute day-00 directory printed above. Do not edit the tracked placeholder.
3. Open `data/powerbi-workspace/CIP Identity.pbip` in a recent Power BI Desktop. No cloud sign-in is needed for Desktop local import. Approve only the explicitly selected local synthetic folder if prompted.
4. Refresh and compare the three enterprise measures and every source row with the export manifest; inspect the cohort distribution. The as-of label comes from the same export directory.
5. To prove a second refresh, use Transform data > Edit parameters > ExportRoot and choose the second snapshot; apply and refresh. Compare expected values with the manifest, label, and actual displayed metrics. Do not save local paths, caches or data back to source control.
6. Run the DAX query below in DAX Query View against each refreshed model.

```dax
EVALUATE
ROW("Enterprise persons", [Enterprise persons],
    "Multi-source persons", [Multi-source persons],
    "Multi-source person share", [Multi-source person share],
    "As of snapshot", [As of snapshot])
EVALUATE
SUMMARIZECOLUMNS(Coverage[source], "Records", [Source records],
   "Distinct persons within source", [Source distinct persons], "Linked-record share", [Linked-record share])
```

## Semantics
Persons has one row per public person_id. First-observed month is an identity cohort, not acquisition, purchase, or retention. Coverage has one row per source and no historical grain. Linked-record share counts cluster membership >1, including same-source duplicates. Cross-source persons overlap, so source measures deliberately return blank across multiple source rows; never sum source persons to calculate enterprise persons. The tables are intentionally disconnected, with no unsafe source filter on enterprise metrics. SNAPSHOT label is a run label, not event time. No Delta transaction claims, cloud refresh, or RLS claims.

## Verification
JSON and semantic bindings require validation, and actual Power BI Desktop refresh is a separate acceptance gate. No sensitive data, machine paths or local cache belong in Git. The example parameter path is a placeholder, not a real data directory.

A Windows Power BI Desktop rehearsal of the **original semantic model** refreshed both
generated snapshots and reconciled DAX results: day-00 1,626 resolved persons and 377
multi-source persons; day-01 1,654 resolved persons and 385 multi-source persons
(23.2769% share), with all four source coverage rows matching the day-01 manifest.
This proves the original model's local refresh/measure path, not the polished report's
rendering. The checked-in polished report has passed static JSON/binding/layout
validation; re-open and repeat the same Desktop check before claiming its runtime
acceptance. No Service deployment or real customer data was involved.

From the repository root, run the offline source and hand-check validator:

```powershell
python examples/powerbi/qa/check_contract.py
```

Optional online schema validation requires `jsonschema` and `referencing` and retrieves
Microsoft's published JSON schema definitions. It is not a DAX or Desktop runtime test:

```powershell
python -m pip install jsonschema referencing
python examples/powerbi/qa/validate_schemas.py
```
