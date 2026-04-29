# Trash Can Cleaning CRM Adaptation Kit

This is a GitHub-ready handoff kit for adapting the local-first `outreach-engine` Python app into an in-house CRM for a trash can cleaning side business.

It includes the real app code, but sanitized: no `.env`, no SQLite databases, no generated email drafts, no logs, no virtual environment, and no live data exports.

## What Is Included

- `source-outreach-engine/` - sanitized copy of the actual Python app, browser UI, prompts, config, requirements, and tests.
- `docs/USER_GUIDE.md` - non-technical guide for the business owner.
- `docs/CODEX_ADAPTATION_BRIEF.md` - technical brief for Codex.
- `docs/SOURCE_CODE_NOTES.md` - explains what is in the source snapshot.
- `docs/BUSINESS_REQUIREMENTS.md` - worksheet the owner should fill in.
- `docs/DATA_MODEL.md` - proposed CRM tables for customers, jobs, subscriptions, payments, and messages.
- `docs/PORTING_ROADMAP.md` - phased plan for adapting the app.
- `docs/GITHUB_UPLOAD_CHECKLIST.md` - privacy checklist before uploading.
- `prompts/CODEX_PROMPTS.md` - copy/paste prompts for working with Codex.
- `templates/` - safe sample CSVs for customers, jobs, message templates, and pricing.

## How To Use

1. Upload this folder to a new GitHub repo.
2. Read `docs/USER_GUIDE.md`.
3. Fill out `docs/BUSINESS_REQUIREMENTS.md`.
4. Open the repo in Codex.
5. Paste the first prompt from `prompts/CODEX_PROMPTS.md`.
6. Tell Codex to use `source-outreach-engine/` as the source app to port.

## North Star

The adapted CRM should help answer:

- Who is scheduled today?
- Which customers need follow-up?
- Which bins, addresses, and routes are tied to each customer?
- Who owes money?
- What messages have been sent?
- What job history exists for each customer?
- What should happen next?

Keep the first version simple, local-first, and owner-operated.

