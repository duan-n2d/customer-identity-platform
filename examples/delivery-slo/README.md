# Expected-delivery SLI drill

This offline synthetic sidecar distinguishes a report appearing on time
from a report appearing on time with all **required, expected source
deliveries** and a passing reconciliation. It does not alter CIP landing,
Airflow gates, dbt, BI source or Power BI Desktop.

From the repository root (standard-library Python only, no database or
external services):

```bash
PYTHONPATH=src python -m cip.delivery_slo examples/delivery-slo/synthetic.json
```

On PowerShell, use `$env:PYTHONPATH = "src"` before invoking the module.

The example has five due slots: three complete on time, one missing
at deadline (later recovered), and one published degraded (also later
recovered). A repeat publication is not another slot.

- On-time publication: 4/5 = 80%.
- On-time complete and reconciled: 3/5 = 60%.
- Dividing 3 by the four observed on-time publications would hide the
  silent slot; the numerator must use all five expected due slots.
- Late recovery does not rewrite the original deadline verdict. No due
  slots yields a null rate, not 0% or 100%.

## Receipt contract

The independent calendar is scoped to an immutable policy version.
Each expected slot has a unique ID, registration instant before its
deadline, and a nonempty map of required source names to exact expected
delivery watermarks. These opaque tokens require equality, not guessed
ordering; an independently defined source contract must choose them.
Unscheduled sources aren't required for that slot.

Each publication has a unique ID, slot ID, publication instant, observation
instant, strict boolean reconciliation result, and zero or more distinct
source receipts. Each receipt records its source, watermark, received
instant, nonnegative row count, and delivery kind (`rows` or
`explicit_empty`). A zero-row delivery requires the explicit-empty
attestation, not simply an absent file. Receipt timestamps must follow
registration and precede or equal publication; observation cannot precede
publication. The evaluator counts the first qualifying observation at or
before the deadline (inclusive) and separates late recovery. It consumes
only observations at or before the explicit as-of cutoff. Identical
publication duplicates are harmless; conflicting reused IDs are rejected.
No due slots produces null rates.

This is a **consumer availability proxy on supplied receipts**. It trusts
the calendar, watermark, receipt times, observation times and independently
provided reconciliation boolean; it neither authenticates them nor proves
the report was read. A real system must freeze the policy/calendar before
deadlines, capture independently verifiable producer receipts and serving
observations in an append-only or versioned store, and prevent timestamp
fabrication or backdated corrections. It must also verify reconciliation
against independent authoritative inputs. This diagnostic does not declare
an achieved SLA, change sparse incremental delivery semantics, or infer
freshness from file timestamps or a successful Power BI refresh.

## Tests

```bash
PYTHONPATH=src python -m pytest tests/test_delivery_slo.py
```
