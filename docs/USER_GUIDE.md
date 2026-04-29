# User Guide: Working With Codex To Build The CRM

This kit contains the actual Python code from the existing outreach app plus notes for adapting it to a trash can cleaning business.

You do not need to understand all the code first. Codex can inspect it, explain it, and modify it in small steps.

## First Step

Fill out `docs/BUSINESS_REQUIREMENTS.md`. Codex will make better choices if it knows your services, pricing, scheduling rules, job statuses, and payment process.

## How To Talk To Codex

Use small requests:

```text
Read docs/CODEX_ADAPTATION_BRIEF.md and docs/SOURCE_CODE_NOTES.md. Inspect source-outreach-engine. Do not edit yet. Explain how the current app works and the safest first milestone.
```

Then:

```text
Implement Phase 1 from docs/PORTING_ROADMAP.md. Rename visible UI language from outreach to trash can cleaning service CRM. Do not change database tables yet. Run tests after.
```

Avoid broad requests like:

```text
Make this a complete CRM.
```

## Recommended Build Order

1. Rename the app surfaces so the UI feels like a service CRM.
2. Add customer and service-address fields.
3. Add service jobs and job status tracking.
4. Add a Today Route view.
5. Add customer timeline.
6. Add CSV imports for customers and jobs.
7. Add customer message templates.
8. Add manual payment tracking.
9. Add integrations later only after the basics work.

## What To Test Manually

After each change:

- Can I add or edit a customer?
- Can I add phone, email, address, notes, and bin count?
- Can I create a service job?
- Does the job show up on the right date?
- Can I mark it completed, skipped, cancelled, or rescheduled?
- Can I see customer history?
- Can I track unpaid jobs?

## Privacy Rules

Do not upload:

- `.env`
- API keys
- Email passwords or app passwords
- Real customer addresses in a public repo
- SQLite databases with real data
- Logs with personal information
- Payment exports

Use the sample CSVs in `templates/` when testing publicly.

