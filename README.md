# Trash Can Cleaning CRM Adaptation Kit

This folder is a GitHub-ready handoff kit for adapting the local-first `outreach-engine` into an in-house CRM for a trash can cleaning side business.

The goal is not to copy the Fueling Curiosity outreach data. The goal is to give Codex and the business owner a clean brief, data model, workflow map, and prompt pack so the existing app can be reshaped into a service CRM.

## What This Kit Contains

- `docs/USER_GUIDE.md` - non-technical guide for working with Codex on the CRM.
- `docs/CODEX_ADAPTATION_BRIEF.md` - the main technical brief to give Codex in a new repo.
- `docs/BUSINESS_REQUIREMENTS.md` - questions and decisions the owner should fill in first.
- `docs/DATA_MODEL.md` - proposed CRM objects for customers, addresses, subscriptions, jobs, payments, and messages.
- `docs/PORTING_ROADMAP.md` - step-by-step plan for adapting the current outreach app.
- `docs/GITHUB_UPLOAD_CHECKLIST.md` - what to include and what to keep private.
- `templates/` - CSV starter files for importing real customer and job data later.
- `prompts/` - reusable Codex prompts for each adaptation phase.

## Recommended Repo Shape

Create a new GitHub repo for the side business, for example:

```text
trash-can-cleaning-crm/
  README.md
  docs/
    USER_GUIDE.md
    BUSINESS_REQUIREMENTS.md
    DATA_MODEL.md
    PORTING_ROADMAP.md
    CODEX_ADAPTATION_BRIEF.md
    GITHUB_UPLOAD_CHECKLIST.md
  prompts/
    CODEX_PROMPTS.md
  templates/
    customers.sample.csv
    service_jobs.sample.csv
    message_templates.sample.csv
    price_book.sample.csv
```

If the current `outreach-engine` source code is used as the starting point, copy only code and safe sample files. Do not copy `.env`, SQLite databases, generated draft emails, logs, or real customer/contact data.

## Quick Start For The Owner

1. Read `docs/USER_GUIDE.md`.
2. Fill out `docs/BUSINESS_REQUIREMENTS.md`.
3. Upload this kit to a new GitHub repo.
4. Add a clean copy of the app source or ask Codex to scaffold one from the brief.
5. Open the repo in Codex and paste the first prompt from `prompts/CODEX_PROMPTS.md`.

## North Star

The CRM should help the owner answer:

- Who is scheduled today?
- Which customers need follow-up?
- Which bins, addresses, and routes are tied to each customer?
- Who owes money?
- What messages have been sent?
- What job history exists for each customer?
- What should I do next?

Keep the first version simple, local-first, and owner-operated.
