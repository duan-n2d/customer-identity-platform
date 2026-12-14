{{ config(materialized='incremental', on_schema_change='append_new_columns') }}
select person_id, n_sources
from {{ ref('dim_customer_public') }}
