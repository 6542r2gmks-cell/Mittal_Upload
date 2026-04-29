# Codex Adaptation Brief

## Mission

Adapt the existing local-first outreach CRM into an in-house CRM for a trash can cleaning business.

The source app currently supports lead discovery, review queues, email drafts, response monitoring, timelines, and SQLite persistence. The target app should support customers, service addresses, routes, cleaning jobs, subscriptions, payment status, reminders, and customer history.

## Product Principles

- Local-first until the owner explicitly asks for hosted deployment.
- Human-operated. Do not auto-send customer messages without review.
- Keep the first version simple and reliable.
- Preserve data safety: no destructive migrations without tests and backup guidance.
- Prefer small milestones over broad rewrites.
- Keep the UI practical and dense enough for daily operations.

## Current App Concepts To Reuse

| Existing concept | New CRM concept |
| --- | --- |
| contacts | customers |
| organization | customer name or account name |
| contact email | customer email |
| source URL | lead source or customer signup source |
| outreach_threads | customer service history or active service relationship |
| outreach_touches | customer timeline events |
| drafts | message drafts |
| campaigns | service routes or marketing campaigns, depending on feature |
| deal_tracker | sales/customer lifecycle tracker |
| Today Queue | Today Route / Ops Queue |
| Discovery Lab | Lead Intake |
| Draft Studio | Message Center |
| Response Monitor | Customer Replies |

## Target CRM Modules

### Today Route

Shows jobs scheduled today with:

- customer name
- service address
- bin count
- job type
- route order
- job status
- payment status
- notes and gate/access instructions

### Customers

Stores:

- name
- phone
- email
- billing address
- service addresses
- customer type: residential, HOA, commercial, municipal, other
- lead source
- lifecycle status
- notes

### Service Jobs

Stores:

- scheduled date
- service window
- service address
- bin count
- job type: one_time, recurring, initial_deep_clean, add_on, skipped, reservice
- status: requested, quoted, scheduled, in_progress, completed, skipped, cancelled, no_show
- crew/owner assignment
- price
- payment status
- before/after photo references, optional later
- internal notes

### Subscriptions

Stores:

- plan name
- frequency: weekly, biweekly, monthly, quarterly
- next service date
- price per visit
- active/paused/cancelled status
- preferred service day

### Payments

Start manual:

- amount due
- amount paid
- payment status
- payment method
- invoice/reference number
- paid date

Integrations can come later.

### Message Center

Drafts customer messages for:

- quote response
- appointment confirmation
- day-before reminder
- job completed
- payment follow-up
- skipped weather/service delay
- reactivation offer

## Suggested First Milestone

Milestone 1 should be mostly UI language and documentation:

- Rename visible UI text from outreach language to service CRM language.
- Keep existing schema stable.
- Add docs explaining which tables will later be migrated.
- Add or update tests only where visible labels are tested.

This creates a usable prototype without risking data loss.

## Suggested Second Milestone

Add new tables while keeping old tables intact:

- `customers`
- `service_addresses`
- `service_jobs`
- `subscriptions`
- `payments`
- `message_templates`

Add migration tests and sample CSV imports.

## Suggested Third Milestone

Make Today Queue service-job driven:

- Show upcoming jobs.
- Add status transitions.
- Add quick actions: complete, skip, reschedule, add note, mark paid.
- Keep customer timeline updated.

## Existing Files Worth Inspecting First

In the current app, inspect these files before editing:

- `outreach-engine/README.md`
- `outreach-engine/src/db.py`
- `outreach-engine/src/ui_server.py`
- `outreach-engine/src/ui_queries.py`
- `outreach-engine/src/static/index.html`
- `outreach-engine/src/static/app.js`
- `outreach-engine/src/static/app.css`
- `outreach-engine/src/cli.py`
- `outreach-engine/tests/`

## Non-Goals For The First Version

- Multi-user auth.
- Mobile app.
- Automatic SMS sending.
- Payment processor integration.
- Complex route optimization.
- Hosted deployment.

These can come after the owner can reliably run customers, jobs, and payments locally.

## Acceptance Criteria For A Useful MVP

- Owner can add and edit a customer.
- Owner can add at least one service address per customer.
- Owner can schedule a job.
- Today Route shows jobs due today.
- Owner can mark a job completed, skipped, cancelled, or rescheduled.
- Customer timeline shows job and message history.
- Owner can track unpaid jobs.
- CSV import works for customers and jobs.
- Tests pass.
- Private data is ignored by Git.

