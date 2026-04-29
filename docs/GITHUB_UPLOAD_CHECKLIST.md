# GitHub Upload Checklist

Use this before uploading the CRM starter to GitHub.

## Safe To Upload

- Source code.
- Docs in this kit.
- Sample CSV files with fake data.
- `.env.example`.
- Tests.
- Prompt files.
- Screenshots with fake data.

## Do Not Upload

- `.env`
- API keys
- Email passwords
- App passwords
- Real customer data
- SQLite databases with real data
- Logs
- Generated emails/messages with real people
- Payment exports
- Photos from service jobs unless intentionally public

## Recommended `.gitignore`

```gitignore
.env
.venv/
__pycache__/
*.pyc
*.db
*.sqlite
*.sqlite3
data/*.db
data/*.sqlite
data/private/
data/imports/private/
data/exports/private/
logs/*.log
photos/private/
.DS_Store
```

## Before First Commit

Run:

```powershell
git status --short
```

Look for accidental private files. If in doubt, do not commit it.

## Suggested First Commit Message

```text
Add trash can cleaning CRM adaptation kit
```

## Suggested Repo Description

```text
Local-first CRM starter for a trash can cleaning service, adapted from an operator-focused outreach workspace.
```

