# Customer Identity Platform

[![ci](https://github.com/duan-n2d/customer-identity-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/duan-n2d/customer-identity-platform/actions/workflows/ci.yml)

Identity resolution and a Customer 360 for a retailer whose customers exist in four systems
(POS, e-commerce, CRM, loyalty) with no shared key. The pipeline decides which records are the
same person, keeps that person's ID **stable** from one daily run to the next, builds the golden
record, enforces data contracts, and supports GDPR-style erasure. Everything runs locally on
Python + DuckDB; the gold layer exports to Delta Lake for Databricks.

The data is synthetic (Vietnamese names, phones, addresses) and generated with a hidden ground
truth, so every number below is measured, not claimed.

## Results

<!-- RESULTS:START -->
Synthetic Vietnamese customer data: **6,000 people**, 23,695 source records across 4 systems, 4 daily increments (seed 7).

| Metric | Result |
|---|---|
| Precision (linked record pairs that are the same person) | **98.78%** |
| Recall on pairs that *can* be linked from the identifiers present | **93.69%** |
| Share of true pairs that share any linking evidence (the data's ceiling) | 39.27% |
| Person-ID stability, record level, day over day | **99.90% to 100.00%** |
| Same, with a naive ID (smallest record key of the cluster) | 99.39% to 99.67% |
| Day-0 load: 21,851 records, train + match + IDs | 24 s |
| Daily run: ~23,695 records, full re-match | 17 s |
<!-- RESULTS:END -->

Full breakdown (per day, error causes, ablation, scale): [docs/evaluation.md](docs/evaluation.md).

## Power BI identity coverage (local demo)

[Power BI Desktop source project](examples/powerbi/README.md) and
[synthetic Gold export contract](docs/powerbi-export.md) show distinct resolved persons,
multi-source person share and separately scoped source coverage using two independently
reconciled snapshots. The report uses local flat Parquet imports, not a live Delta or
Power BI Service connection. Static report and semantic bindings are checked; actual
Desktop refresh against both snapshots remains a separate acceptance gate.

## Delivery reliability (offline drill)

The [expected-delivery SLI example](examples/delivery-slo/README.md) uses an
independent due-slot calendar and synthetic receipts to distinguish on-time
publication (4/5) from on-time complete, reconciled publication (3/5). It
separates late recovery from deadline success, without treating an absent
incremental file as either a confirmed empty delivery or an automatic miss.
This diagnostic is not a production SLA or a new pipeline gate.

## The problem is mostly not the model

Naively linking on phone/email/name merges different people. The data contains traps that real
retail data has, and the pipeline handles each explicitly:

| Trap | Example | Handling |
|---|---|---|
| Household phone | spouses share one number | shared-identifier detection (name/DOB conflict) |
| Store phone hubs | cashier enters the shop's number | hub filter (many records, many distinct names) |
| Recycled numbers | number reassigned to a new owner | DOB conflict blocks the merge |
| Common names | hundreds of "Nguyen Van An" | name alone is never evidence |
| Phone changed | same person, new number | probabilistic model on name + DOB |

The ablation shows why: probabilistic matching alone reaches 0.96 precision but only ~54%
linkable recall; adding a deterministic pass lifts recall to ~99.9% but precision collapses to
0.88 until shared-identifier detection is added. See [docs/decisions.md](docs/decisions.md).

## Architecture

```mermaid
flowchart LR
    subgraph SRC["Sources (4 systems)"]
        direction TB
        POS[POS]
        ECOM[E-commerce]
        CRM[CRM]
        LOY[Loyalty]
    end

    subgraph ING["Ingest and quality"]
        direction TB
        CON{"YAML data contract"}
        Q[("Quarantine and alerts")]
        RAW[("raw")]
        STG[("stg: normalised")]
        CON -- "error" --> Q
        CON -- "pass / warn" --> RAW --> STG
    end

    subgraph RES["Identity resolution"]
        direction TB
        HUB["Hub and shared-identifier detection"]
        MATCH["Splink model + deterministic rules"]
        CLU["Constrained clustering"]
        IDS[("Stable person IDs: registry and events")]
        HUB --> MATCH --> CLU --> IDS
    end

    subgraph GOLD["Gold layer (dbt)"]
        direction TB
        DIM[("dim_customer")]
        PUB[("dim_customer_public: no PII")]
        DBT["32 checks: tests and unit tests"]
        DIM --- DBT
        PUB --- DBT
    end

    subgraph OUT["Consumers"]
        direction TB
        API["FastAPI lookup"]
        DELTA["Delta Lake export"]
        ERASE["Erasure and residue check"]
    end

    SRC --> CON
    STG --> HUB
    IDS --> DIM
    IDS --> PUB
    PUB --> API
    DIM -. "PII key only" .-> API
    PUB --> DELTA
    ERASE -. "deletes from raw, stg, resolve, gold" .-> RAW

    classDef store fill:#e8f1fb,stroke:#2f6db5,color:#0b2a4a
    classDef logic fill:#fff4d6,stroke:#b8860b,color:#4a3600
    classDef guard fill:#fde8e8,stroke:#c0392b,color:#5a1410
    classDef out fill:#e6f6ea,stroke:#2e8b57,color:#0e3b22
    class RAW,STG,IDS,DIM,PUB store
    class HUB,MATCH,CLU,DBT logic
    class CON,Q,ERASE guard
    class API,DELTA out
```

More: [architecture](docs/architecture.md) · [decisions](docs/decisions.md) ·
[runbook](docs/runbook.md) · [Databricks notes](docs/databricks.md) ·
[Airflow DAG](dags/cip_daily.py)

## Quick start

```bash
pip install -e ".[dev]"
cip demo                 # generate -> 4 daily runs -> dbt build -> evaluate -> Delta export
cip report               # regenerate docs/evaluation.md and the results block above
CIP_API_KEY=... cip serve  # lookup API on :8000 (refuses lookups without a key)
pytest                   # unit, property and end-to-end tests
```

No Docker and no cloud account are needed.

## Stack

DuckDB · Splink 5 (Fellegi-Sunter) · dbt-duckdb · Delta Lake (`deltalake`) · FastAPI · pandas ·
rapidfuzz · pytest + hypothesis · ruff · GitHub Actions.

## Honest limits

* Synthetic data. Real data has failure modes the generator does not model.
* The Airflow DAG ([dags/cip_daily.py](dags/cip_daily.py)) is import- and structure-tested in CI
  against real Airflow, but has not been executed by a running scheduler.
* Not run on a real Databricks workspace; the Delta export is verified locally by reading the
  tables back. [docs/databricks.md](docs/databricks.md) lists what is and is not verified.
* Recall is reported over *linkable* pairs (pairs that share some identifier); the rest of the
  true pairs have no shared evidence, so no algorithm could find them.
* Person IDs are sequential (`P00000001`), so they are guessable. The API mitigates this with a
  required key and a public-by-default view (see [architecture](docs/architecture.md#serving));
  opaque IDs would change the ID stability contract and are not done.
* Matching is a full daily recompute (about 20 s for 23k records). That is deliberate and fine
  at this scale; beyond a few million records it would need incremental blocking.

## License

MIT
