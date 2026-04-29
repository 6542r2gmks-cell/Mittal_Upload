# Porting Roadmap

Use this roadmap with Codex. Each phase should end with tests passing and a manual browser check.

## Phase 0: Safety Prep

- Create a new repo or branch.
- Add `.gitignore` rules for `.env`, databases, logs, exports, photos, and private customer CSVs.
- Keep sample files only.
- Confirm the app runs from a clean checkout.

Codex prompt:

```text
Inspect the repo for private data risks before we adapt it. Do not edit yet. Tell me what should be ignored or removed before GitHub upload.
```

## Phase 1: Language Prototype

Goal: make the app feel like a trash can cleaning CRM without changing schema.

- Rename visible labels:
  - Outreach Workspace -> Service CRM
  - Today Queue -> Today Route
  - Lead Review -> Customer Review
  - Discovery Lab -> Lead Intake
  - Draft Studio -> Message Center
  - Response Monitor -> Customer Replies
- Replace outreach-specific helper text.
- Keep existing database tables unchanged.

Acceptance:

- App still starts.
- Main queues still load.
- Tests pass or are updated only for label changes.

## Phase 2: Add Service CRM Tables

Goal: add real service CRM structures.

- Add `customers`.
- Add `service_addresses`.
- Add `service_jobs`.
- Add `subscriptions`.
- Add `payments`.
- Add `message_templates`.
- Add `customer_events`.

Keep old outreach tables during the transition. Do not delete them yet.

Acceptance:

- `init-db` creates the new tables.
- Existing tests still pass.
- New schema tests verify columns and foreign keys.

## Phase 3: Customer Import

Goal: import existing customers from CSV.

- Add importer for `templates/customers.sample.csv`.
- Normalize phone and email.
- Avoid duplicate customers by email, phone, and customer/address match.
- Add import report.

Acceptance:

- Sample import works.
- Duplicate sample rows do not create duplicate customers.
- Import errors are readable.

## Phase 4: Service Jobs

Goal: create and operate jobs.

- Add job creation endpoint or CLI command.
- Add job list query.
- Add status transitions.
- Add timeline events when status changes.

Acceptance:

- Owner can create a scheduled job.
- Today Route shows today and overdue scheduled jobs.
- Complete/skip/cancel actions update history.

## Phase 5: Today Route UI

Goal: make the daily workflow useful.

Show:

- scheduled date
- route order
- customer
- service address
- bin count
- job type
- payment status
- access notes
- quick actions

Acceptance:

- Jobs can be filtered by date/status.
- Route order is stable.
- Customer details open from a job.

## Phase 6: Message Center

Goal: adapt draft-generation into customer messaging.

Templates:

- quote reply
- booking confirmation
- day-before reminder
- job completed
- weather delay
- payment follow-up

Acceptance:

- Drafts are generated from customer/job data.
- Owner can edit before using.
- No auto-send behavior is introduced.

## Phase 7: Payments

Goal: manual payment tracking.

- Add payment status to jobs.
- Add payment records.
- Add unpaid queue.
- Add payment reminder draft.

Acceptance:

- Owner can mark a job paid.
- Unpaid jobs are visible.
- Customer timeline records payments.

## Phase 8: Cleanup Old Outreach Concepts

Only after service CRM flows work:

- Rename or retire old outreach-specific tables/modules.
- Remove discovery-specific features that are no longer needed.
- Keep migrations reversible or documented.

Acceptance:

- No broken references to removed modules.
- Tests reflect the service CRM domain.
- README and user guide match the app.

