# Codex Prompt Pack

Use these prompts one at a time. Let Codex finish, test, and explain before moving to the next phase.

## 1. Repo Orientation

```text
Read docs/CODEX_ADAPTATION_BRIEF.md, docs/BUSINESS_REQUIREMENTS.md, docs/DATA_MODEL.md, and docs/PORTING_ROADMAP.md. Then inspect the codebase. Do not edit yet. Summarize the current architecture, the safest first milestone, and the files most likely to change.
```

## 2. Privacy Check

```text
Inspect this repo for files that should not be uploaded to GitHub, including databases, logs, environment files, generated messages, and real customer/contact data. Update .gitignore if needed. Do not delete anything without asking.
```

## 3. First UI Rename

```text
Implement Phase 1 from docs/PORTING_ROADMAP.md. Rename visible app language from outreach CRM to trash can cleaning service CRM, but do not change database schema yet. Keep the app running and update tests only where labels changed.
```

## 4. New Schema

```text
Implement Phase 2 from docs/PORTING_ROADMAP.md. Add the new service CRM tables from docs/DATA_MODEL.md while keeping the old tables intact. Add tests that verify the new tables, important columns, indexes, and foreign keys.
```

## 5. Customer Import

```text
Implement Phase 3 from docs/PORTING_ROADMAP.md. Add CSV import for templates/customers.sample.csv into the new customer and service address tables. Avoid duplicates. Add tests and clear import summary output.
```

## 6. Service Jobs

```text
Implement Phase 4 from docs/PORTING_ROADMAP.md. Add service job creation, listing, and status transitions. Log customer timeline events for scheduled, completed, skipped, cancelled, and rescheduled jobs. Add tests.
```

## 7. Today Route

```text
Implement Phase 5 from docs/PORTING_ROADMAP.md. Convert the Today Queue into a Today Route view backed by service_jobs. Show customer, address, bin count, job type, route order, status, payment status, and access notes. Add quick actions for complete, skip, cancel, and reschedule.
```

## 8. Message Templates

```text
Implement Phase 6 from docs/PORTING_ROADMAP.md. Add message templates for quote replies, booking confirmations, service reminders, completion messages, weather delays, and payment follow-ups. Draft messages from customer/job data and require human review before use.
```

## 9. Payments

```text
Implement Phase 7 from docs/PORTING_ROADMAP.md. Add manual payment tracking for service jobs, an unpaid jobs queue, customer timeline entries for payments, and payment reminder draft support.
```

## 10. Explain A Change

```text
Explain the latest code changes in plain English for a non-programmer owner. Include what changed, how to test it, and what not to touch yet.
```

## 11. Ask For A Small Fix

```text
The app currently does this unexpected behavior: [describe it]. Please inspect the relevant files, fix the smallest root cause, and run the focused tests.
```

