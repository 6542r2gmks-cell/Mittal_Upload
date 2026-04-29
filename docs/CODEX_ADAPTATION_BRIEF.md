# Codex Adaptation Brief

## Mission

Adapt the existing local-first outreach CRM into an in-house CRM for a trash can cleaning business.

The source app already has useful working pieces:

- SQLite persistence
- Python CLI
- local browser UI
- contact timelines
- daily queues
- email draft staging
- reply syncing
- tests
- AI prompt structure

The target app should support:

- customers
- service addresses
- cleaning jobs
- recurring subscriptions
- Today Route
- customer messages
- payment status
- customer history

## Product Principles

- Local-first unless the owner asks for hosted deployment.
- Human-operated. Do not auto-send messages.
- Keep the first version simple and reliable.
- Preserve data safety.
- Prefer small milestones over rewrites.
- Reuse existing tests and patterns where practical.

## Concept Mapping

| Existing outreach concept | Trash can cleaning CRM concept |
| --- | --- |
| contacts | customers |
| organization | customer/account name |
| source URL | lead source or signup source |
| outreach_threads | service relationship/history |
| outreach_touches | customer timeline events |
| drafts | customer message drafts |
| campaigns | routes or marketing campaigns |
| deal_tracker | customer lifecycle tracker |
| Today Queue | Today Route |
| Discovery Lab | Lead Intake |
| Draft Studio | Message Center |
| Response Monitor | Customer Replies |

## Target Modules

### Today Route

Show scheduled jobs with customer, address, bin count, route order, status, payment status, notes, and quick actions.

### Customers

Store name, phone, email, billing address, service addresses, customer type, lead source, lifecycle status, and notes.

### Service Jobs

Store scheduled date, service window, job type, status, bin count, price, payment status, completion time, and notes.

### Subscriptions

Store frequency, next service date, preferred day, price per visit, and active/paused/cancelled status.

### Payments

Start manual: amount due, amount paid, payment status, method, reference, due date, and paid date.

### Message Center

Draft quote replies, booking confirmations, reminders, completion messages, weather delays, and payment follow-ups.

## Existing Files To Inspect First

- `source-outreach-engine/README.md`
- `source-outreach-engine/src/db.py`
- `source-outreach-engine/src/cli.py`
- `source-outreach-engine/src/ui_server.py`
- `source-outreach-engine/src/ui_queries.py`
- `source-outreach-engine/src/static/index.html`
- `source-outreach-engine/src/static/app.js`
- `source-outreach-engine/src/static/app.css`
- `source-outreach-engine/prompts/`
- `source-outreach-engine/tests/`

## Suggested First Milestone

Rename visible UI language from outreach CRM to service CRM while keeping the database stable. This gives the owner something recognizable without risking schema breakage.

## Acceptance Criteria For MVP

- Owner can add and edit a customer.
- Owner can add at least one service address.
- Owner can schedule a job.
- Today Route shows jobs due today.
- Owner can mark a job completed, skipped, cancelled, or rescheduled.
- Customer timeline shows job and message history.
- Owner can track unpaid jobs.
- CSV import works for customers and jobs.
- Tests pass.

