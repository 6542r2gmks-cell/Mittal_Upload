# Proposed Data Model

This model is intentionally small enough for a first in-house CRM. Start here, then let real operations teach you what to add.

## customers

Primary account/person record.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| customer_name | text | Required |
| email | text | Optional but useful |
| phone | text | Optional but useful |
| customer_type | text | residential, HOA, commercial, municipal, other |
| lifecycle_status | text | lead, quoted, active, paused, past_due, cancelled, do_not_contact |
| lead_source | text | referral, website, flyer, Facebook, Google, HOA, other |
| billing_address | text | Optional if same as service address |
| notes | text | Internal notes |
| created_at | text | ISO timestamp |
| updated_at | text | ISO timestamp |

## service_addresses

A customer may have one or more service locations.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| customer_id | integer | Foreign key to customers |
| street | text | Required |
| city | text | Required |
| state | text | Required |
| postal_code | text | Required |
| neighborhood | text | Useful for routes |
| gate_code | text | Keep private |
| access_notes | text | Where bins are stored, parking, dogs, etc. |
| default_bin_count | integer | Typical number of bins |
| active | integer | 1 or 0 |
| created_at | text | ISO timestamp |
| updated_at | text | ISO timestamp |

## service_jobs

One scheduled visit.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| customer_id | integer | Foreign key |
| service_address_id | integer | Foreign key |
| subscription_id | integer | Optional foreign key |
| scheduled_date | text | YYYY-MM-DD |
| service_window | text | morning, afternoon, exact time, etc. |
| route_order | integer | Manual route ordering |
| job_type | text | one_time, recurring, initial_deep_clean, add_on, reservice |
| status | text | requested, quoted, scheduled, in_progress, completed, skipped, cancelled, no_show |
| bin_count | integer | Number of bins |
| quoted_price | real | Expected price |
| final_price | real | Actual charged amount |
| payment_status | text | unpaid, invoiced, paid, waived, refunded |
| completed_at | text | ISO timestamp |
| crew_notes | text | Private operational notes |
| customer_notes | text | Customer-facing summary, optional |
| created_at | text | ISO timestamp |
| updated_at | text | ISO timestamp |

## subscriptions

Recurring plan attached to a customer/address.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| customer_id | integer | Foreign key |
| service_address_id | integer | Foreign key |
| plan_name | text | Monthly, biweekly, quarterly, custom |
| frequency | text | weekly, biweekly, monthly, quarterly |
| preferred_day | text | Monday, Tuesday, etc. |
| next_service_date | text | YYYY-MM-DD |
| price_per_visit | real | Manual first |
| status | text | active, paused, cancelled |
| created_at | text | ISO timestamp |
| updated_at | text | ISO timestamp |

## payments

Manual payment tracking for the first version.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| customer_id | integer | Foreign key |
| service_job_id | integer | Optional foreign key |
| amount_due | real | Required |
| amount_paid | real | Default 0 |
| payment_status | text | unpaid, partial, paid, refunded, waived |
| payment_method | text | cash, card, check, Venmo, Zelle, Stripe, Square |
| reference | text | Invoice or transaction id |
| due_date | text | YYYY-MM-DD |
| paid_at | text | ISO timestamp |
| notes | text | Internal notes |
| created_at | text | ISO timestamp |
| updated_at | text | ISO timestamp |

## message_templates

Reusable customer message templates.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| template_key | text | quote_reply, reminder, completed, payment_followup |
| channel | text | email, sms, phone_script |
| subject | text | Email subject |
| body | text | Template body with placeholders |
| active | integer | 1 or 0 |
| created_at | text | ISO timestamp |
| updated_at | text | ISO timestamp |

## customer_events

Unified timeline.

| Field | Type | Notes |
| --- | --- | --- |
| id | integer | Primary key |
| customer_id | integer | Foreign key |
| service_job_id | integer | Optional foreign key |
| event_type | text | job_scheduled, job_completed, payment_received, message_sent, note_added |
| occurred_at | text | ISO timestamp |
| summary | text | Short display text |
| payload_json | text | Flexible detail |
| created_at | text | ISO timestamp |

