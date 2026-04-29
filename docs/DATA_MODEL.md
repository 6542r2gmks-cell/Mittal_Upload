# Proposed Data Model

## customers

| Field | Notes |
| --- | --- |
| id | Primary key |
| customer_name | Required |
| email | Optional |
| phone | Optional |
| customer_type | residential, HOA, commercial, municipal, other |
| lifecycle_status | lead, quoted, active, paused, past_due, cancelled, do_not_contact |
| lead_source | referral, website, flyer, Facebook, Google, HOA, other |
| billing_address | Optional |
| notes | Internal notes |
| created_at | ISO timestamp |
| updated_at | ISO timestamp |

## service_addresses

| Field | Notes |
| --- | --- |
| id | Primary key |
| customer_id | Foreign key |
| street | Required |
| city | Required |
| state | Required |
| postal_code | Required |
| neighborhood | Route grouping |
| gate_code | Private |
| access_notes | Bin location, parking, dogs, etc. |
| default_bin_count | Typical bin count |
| active | 1 or 0 |
| created_at | ISO timestamp |
| updated_at | ISO timestamp |

## service_jobs

| Field | Notes |
| --- | --- |
| id | Primary key |
| customer_id | Foreign key |
| service_address_id | Foreign key |
| subscription_id | Optional |
| scheduled_date | YYYY-MM-DD |
| service_window | morning, afternoon, exact time |
| route_order | Manual route order |
| job_type | one_time, recurring, initial_deep_clean, add_on, reservice |
| status | requested, quoted, scheduled, in_progress, completed, skipped, cancelled, no_show |
| bin_count | Number of bins |
| quoted_price | Expected price |
| final_price | Actual charged |
| payment_status | unpaid, invoiced, paid, waived, refunded |
| completed_at | ISO timestamp |
| crew_notes | Internal notes |
| customer_notes | Optional customer-facing summary |
| created_at | ISO timestamp |
| updated_at | ISO timestamp |

## subscriptions

| Field | Notes |
| --- | --- |
| id | Primary key |
| customer_id | Foreign key |
| service_address_id | Foreign key |
| plan_name | Monthly, biweekly, quarterly, custom |
| frequency | weekly, biweekly, monthly, quarterly |
| preferred_day | Route day |
| next_service_date | YYYY-MM-DD |
| price_per_visit | Manual first |
| status | active, paused, cancelled |
| created_at | ISO timestamp |
| updated_at | ISO timestamp |

## payments

| Field | Notes |
| --- | --- |
| id | Primary key |
| customer_id | Foreign key |
| service_job_id | Optional |
| amount_due | Required |
| amount_paid | Default 0 |
| payment_status | unpaid, partial, paid, refunded, waived |
| payment_method | cash, card, check, Venmo, Zelle, Stripe, Square |
| reference | Invoice or transaction id |
| due_date | YYYY-MM-DD |
| paid_at | ISO timestamp |
| notes | Internal notes |
| created_at | ISO timestamp |
| updated_at | ISO timestamp |

## customer_events

Timeline table for jobs, messages, payments, and notes.

