select first_seen_month, count(*) as customers
from {{ ref('dim_customer_public') }}
where person_id in (select person_id from {{ ref('customer_activation_daily') }})
group by first_seen_month
