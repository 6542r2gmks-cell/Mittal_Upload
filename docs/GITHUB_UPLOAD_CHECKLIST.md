# GitHub Upload Checklist

## Safe To Upload

- Source code
- Docs
- Tests
- Prompt files
- Sample CSV files with fake data
- `.env.example`

## Do Not Upload

- `.env`
- API keys
- Email passwords
- Real customer data
- SQLite databases
- Logs
- Generated messages with real people
- Payment exports
- Private photos

## Before Commit

Run:

```powershell
git status --short
```

Look for accidental private files before committing.

