# outreach-engine

`outreach-engine` is a local-first outreach CRM for Fueling Curiosity. It keeps discovery, draft review, reply verification, and IMAP draft staging in one operator workspace without auto-sending mail.

## Core Workflow

Daily operating model:

1. `Discovery Lab` fills the backlog with net-new organizations and candidate contacts.
2. You review and promote the right leads.
3. `Draft Studio` creates, reviews, and stages drafts into IMAP Drafts.
4. You send manually from your mailbox.
5. `Response Monitor` syncs inbound replies, shows the actual evidence, and lets you verify the classification before the CRM state changes.

The app never auto-sends. Human review is still required before any email leaves the mailbox.

## Requirements

- Python 3.11+
- An IMAP mailbox with SSL enabled

## Setup

Create a virtual environment:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Install dependencies:

```powershell
pip install -r requirements.txt
```

Copy the environment file and fill in your credentials:

```powershell
Copy-Item .env.example .env
```

Edit `config.yaml` to set:

- `imap_host` if you do not want to rely on `IMAP_HOST` in `.env`
- `sent_folder`
- `drafts_folder`
- cooldown settings if you want different review windows

Initialize the database:

```powershell
python -m src.cli init-db
```

## IMAP Folder Discovery

List folders first so you can confirm the correct Sent and Drafts folder names for your provider:

```powershell
python -m src.cli list-folders
```

Providers vary. Common Sent folder names include `Sent`, `Sent Items`, `[Gmail]/Sent Mail`, and `INBOX.Sent`. Common Drafts folder names include `Drafts`, `[Gmail]/Drafts`, and `INBOX.Drafts`.

If sync or staging fails, run `list-folders` again and update `config.yaml`.

## UI-First Workflow

Start the local app:

```powershell
python -m src.cli serve-ui --open-browser
```

Primary lanes:

- `Today Queue`
  - Run the daily operator loop from one prioritized queue.
  - Combines reply verification, ready-to-promote discovery work, promoted threads without drafts, drafts needing review, and approved drafts ready to stage.
- `Discovery Lab`
  - Intake and triage only.
  - Review fit, save manually found emails, mark leads ready, suppress bad fits, and promote when appropriate.
- `Draft Studio`
  - Compose, review, lint-check, approve, and stage.
  - Preview reuses the current local draft when one already exists.
- `Response Monitor`
  - Verify reply evidence and confirm the resulting CRM action.
  - Ambiguous replies are held for review instead of being auto-attached to the wrong thread.

Recommended daily loop:

1. Open `Today Queue`.
2. Clear `needs verification` replies first.
3. Promote any `ready to promote` discovery leads you want to work.
4. Review `promoted/no draft` and `needs review` items.
5. Stage only the approved drafts.
6. Send manually from your IMAP Drafts folder.
7. Run `Sync Sent` and `Sync Inbox` to reconcile the CRM.

### Example Workflow

```powershell
python -m src.cli init-db
python -m src.cli list-folders
python -m src.cli sync-sent
python -m src.cli import-prospects data/prospects.sample.csv
python -m src.cli import-suppression data/suppression_list.sample.csv
python -m src.cli discover-targets --keywords "science museums Texas" "oil and gas magazines USA" "STEM influencer kids science"
python -m src.cli review-prospects
python -m src.cli generate-drafts
python -m src.cli stage-drafts
python -m src.cli export-drafts
python -m src.cli sync-inbox
python -m src.cli show-stats
```

## Commands

- `python -m src.cli init-db`
- `python -m src.cli list-folders`
- `python -m src.cli sync-sent [--full-resync] [--since YYYY-MM-DD]`
- `python -m src.cli sync-inbox [--full-resync] [--since YYYY-MM-DD]`
- `python -m src.cli import-prospects PATH`
- `python -m src.cli import-suppression PATH`
- `python -m src.cli discover-targets --keywords "science museums Texas"`
- `python -m src.cli discover-targets --keyword-file data/discovery_keywords.sample.txt`
- `python -m src.cli auto-review-discovery --source-type educators --limit 20`
- `python -m src.cli daily-discovery-refill`
- `python -m src.cli admin-repair`
- `python -m src.cli validate-workspace`
- `python -m src.cli review-prospects`
- `python -m src.cli generate-drafts [--category museum|magazine|influencer] [--dry-run]`
- `python -m src.cli stage-drafts [--dry-run]`
- `python -m src.cli export-drafts`
- `python -m src.cli show-stats`
- `python -m src.cli serve-ui [--open-browser]`

## Output Files

- SQLite database: `data/outreach_engine.db`
- Review CSV: `data/review_results.csv`
- Discovery CSVs:
  - `data/new_targets.csv`
  - `data/enriched_contacts.csv`
- Draft export CSV: `data/draft_queue.csv`
- Draft message files: `data/draft_eml/*.eml`
- Logs: `logs/outreach-engine.log`

## Discovery Rules

- Discovery can run on the daily refill schedule, but it never auto-promotes and never auto-drafts.
- Discovery optimizes for distinct organizations first and caps sibling-email flooding per org.
- Helper CSVs in `data/` are treated as reports/worklists unless you explicitly import them.
- Discovery LLM assistance is optional, separately budgeted, and never uses the drafting path automatically.

## Discovery Notes

Discovery uses public search results and direct website pages such as contact, about, media, and staff pages. It intentionally blocks many social and login-heavy domains. Renewable-focused outlets are excluded by default using domain and content keyword filters.

Discovery is intentionally strict now:

- search can continue across multiple public result pages per keyword using `discovery_search_result_pages`
- a new discovery must include a direct email address
- only `science_museum`, `oil_gas_publication`, and `stem_influencer` discoveries are inserted
- STEM influencer discoveries must show relevant activity within the last 6 months
- contact-page-only discoveries without a direct email are not inserted

If a page does not meet those rules, it is skipped instead of being stored as a weak lead.

## AI Usage

AI is limited to three tasks:

- first-touch draft generation
- ambiguous reply classification
- optional discovery assistance

The app keeps those tasks separate:

- reply classification can use a different model chain than drafting
- discovery assistance has its own daily budget
- preview should reuse existing draft content when possible instead of burning new generation calls
- model calls are audited so you can see what task used the model and when

## Validation Loop

Use the workspace validator when you want one repeatable health check after a code change, sync repair, or discovery automation pass:

```powershell
python -m src.cli validate-workspace
```

What it checks:

- Python source compilation across `src/` and `tests/`
- the core regression suite for sync, discovery, UI, and reply-system behavior
- live database sanity checks for:
  - SQLite integrity
  - foreign key health
  - stale running operations
  - reply/thread ownership mismatches
  - ready-to-promote discovery leads missing validation URLs
  - bounced contacts that still have active drafts
  - obvious system-noise replies still sitting in the pending review queue

Useful flags:

- `python -m src.cli validate-workspace --skip-tests`
- `python -m src.cli validate-workspace --skip-db`
- `python -m src.cli validate-workspace --module tests.test_validation`

## Troubleshooting

### IMAP login issues

- Confirm `IMAP_USERNAME` and `IMAP_PASSWORD` in `.env`.
- Confirm the host and port.
- If your provider requires an app password, use that instead of your main password.

### Sent folder naming issues

- Use `python -m src.cli list-folders`.
- Update `sent_folder` in `config.yaml`.
- For Gmail-style accounts, `[Gmail]/Sent Mail` is common.

### Drafts folder naming issues

- Use `python -m src.cli list-folders`.
- Update `drafts_folder` in `config.yaml`.
- Some providers only allow append to a specific Drafts path.

### Reply monitoring looks incomplete

- Run `python -m src.cli sync-inbox` to pull recent inbox mail into SQLite.
- Inbox matching is conservative. Exact-email matches are strongest; unique-domain and organization-mention matches are used more cautiously.
- For website form submissions, use the local UI to log manual outreach after you paste the message into the site.

### Discovery returns weak results

- Try more specific keywords.
- Use region qualifiers like `Texas`, `Gulf Coast`, or `USA`.
- Run discovery again after expanding `discovery_allowed_domains` or adjusting `discovery_blocked_domains`.

## Design Notes

- SQLite is the source of truth.
- IMAP is used for sent-mail sync and draft staging only.
- Historical sync is incremental through IMAP UID state when available.
- Normalization is conservative, especially around plus-addressing.
