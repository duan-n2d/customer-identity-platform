# Power BI synthetic Gold export

Run from the CIP repository root after installing the project with its development dependencies:

```powershell
python -m cip.export_powerbi --output data
```

Use a **new** output directory, not an existing data folder. This command builds a fixed
700-person seed-5 synthetic world in a temporary warehouse, runs the real pipeline and dbt
build for day 0 and day 1, then writes two independent snapshots. No external input path or
PII export option exists. Temporary generated landing data and warehouse are not published.
An existing output will be rejected before generation; the output parent must exist.
Publication is a single same-volume directory rename with no replacement allowed
(Windows rename or Linux renameat2 with RENAME_NOREPLACE). A racing target remains
untouched; unsupported platforms/filesystems fail closed rather than publish
a partial directory. The generated snapshots become visible together.

Each snapshot contains these two flat Parquet tables and a JSON acceptance manifest:

| File | Grain | Fields |
| --- | --- | --- |
| dim_customer_public.parquet | One resolved person | person_id, age_band, n_sources, n_records, is_multi_source, first_seen_month |
| fct_identity_coverage.parquet | One source | source, records, persons, share_linked |

Use the manifest to reconcile enterprise distinct persons, multi-source persons and source
coverage. The person cohort is first-observed identity, **not purchase retention**.
The source linked share counts records belonging to clusters of size >1, including
multiple records from the same source; it is not the multi-source person rate.
Source-person counts overlap and must not be summed for enterprise customers.
The fact has no date grain; label it as-of the selected snapshot.

For Desktop refresh, point the import parameter to `data/day-00`, compare the report with
that directory's manifest, then repoint to `data/day-01` and refresh. This is a local flat
file import, not a live Delta connector or Power BI Service tenant refresh. No hosting,
cloud account, production data, or actual customer IDs are used.

The test fixture independently checks CRM 3/3 linked and web 1/2 linked, three enterprise
persons, one multi-source person and two distinct persons in each source.


Observed Windows acceptance run (DuckDB 2.0.1, dbt 1.12.8, dbt-duckdb 1.9.6):
resolved people 1,626 -> 1,654, multi-source resolved people 377 -> 385, and
multi-source share 23.1857% -> 23.2769%. These are **resolved clusters**, not ground
truth unique customers: the small fixture intentionally contains noisy source records.
The 700 generated people are not the denominator. Read the actual manifest for your run;
matching implementations or dependency versions can change these counts. Both dbt builds
passed all 32 steps (models, tests and seed); the exported data also reconciled against
independent SQL over the resolved record view.

Open the [Power BI Desktop source project](../examples/powerbi/README.md) for a safe local working-copy and refresh walkthrough.
