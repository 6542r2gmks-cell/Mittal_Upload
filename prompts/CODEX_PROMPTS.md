# Codex Prompt Pack

## 1. Repo Orientation

```text
Read docs/CODEX_ADAPTATION_BRIEF.md, docs/SOURCE_CODE_NOTES.md, docs/BUSINESS_REQUIREMENTS.md, docs/DATA_MODEL.md, and docs/PORTING_ROADMAP.md. Then inspect source-outreach-engine/src, source-outreach-engine/tests, source-outreach-engine/prompts, source-outreach-engine/config.yaml, and source-outreach-engine/README.md. Do not edit yet. Summarize the current architecture, the safest first milestone, and the files most likely to change.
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

