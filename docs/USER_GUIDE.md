# User Guide: Working With Codex To Build The CRM

This guide is for the trash can cleaning business owner. You do not need to know the whole codebase before starting. Codex can help you adapt it one step at a time if you give it clear business decisions and test the app after each change.

## The Big Idea

The current app is an outreach CRM. It already has useful bones:

- A local browser UI.
- A SQLite database.
- Contacts and timelines.
- Queues for daily work.
- Email draft and reply workflows.
- Import/export patterns.

Your version should become a service CRM:

- Customers instead of outreach leads.
- Service addresses instead of organizations.
- Jobs instead of outreach threads.
- Routes instead of discovery campaigns.
- Reminders and follow-ups instead of sales follow-up only.
- Payments and subscription status instead of draft staging.

## Before Asking Codex To Code

Fill out `BUSINESS_REQUIREMENTS.md` first. Codex can make better changes when it knows your business rules.

At minimum, decide:

- What service packages you sell.
- How pricing works.
- Whether customers are one-time, subscription, or both.
- What job statuses you use.
- How you schedule routes.
- What customer messages you want to send.
- Whether payment tracking is manual, Stripe, Square, QuickBooks, or something else.

## How To Talk To Codex

Use small, concrete requests. Good examples:

```text
Read docs/CODEX_ADAPTATION_BRIEF.md and docs/DATA_MODEL.md. Then inspect the current app and propose the smallest first milestone to turn it into a customer/job CRM.
```

```text
Implement milestone 1: rename the UI language from outreach leads to customers and service jobs. Do not change database tables yet. Run tests after the change.
```

```text
Add a service_jobs table and show upcoming jobs in the Today queue. Include tests and a sample CSV import.
```

Avoid huge requests like:

```text
Make this a complete CRM.
```

That gives Codex too much room to guess.

## Recommended Build Order

1. Rename the app surfaces so the UI feels like a cleaning business CRM.
2. Add the core customer and service-address fields.
3. Add service jobs and job status tracking.
4. Add Today route view.
5. Add customer timeline.
6. Add CSV imports for existing customers and upcoming jobs.
7. Add message templates for quotes, reminders, job completion, and payment follow-up.
8. Add payment status manually first.
9. Add route maps, payment integrations, or SMS only after the basics work.

## What To Test Manually

After each Codex change, open the app and check:

- Can I add a customer?
- Can I edit customer phone, email, address, and notes?
- Can I create a job?
- Does the job show up on the right date?
- Can I mark it scheduled, completed, skipped, or cancelled?
- Can I see customer history?
- Can I import from CSV without breaking existing records?

## Privacy Rules

Never upload these to GitHub:

- `.env`
- API keys
- Email passwords or app passwords
- Real customer addresses unless the repo is private and you are sure
- SQLite database files with real customers
- Logs containing personal information

Use sample CSV files when working in public.

## When Codex Gets Stuck

Ask it to slow down and inspect:

```text
Pause and explain what files control this workflow. Do not edit yet. Tell me the safest next change.
```

Or ask for a rollback plan before a larger migration:

```text
Before editing the database schema, write the migration plan, risks, and tests you will run.
```

