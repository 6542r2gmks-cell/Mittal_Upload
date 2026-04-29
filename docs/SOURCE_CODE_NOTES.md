# Source Code Notes

`source-outreach-engine/` contains the sanitized source app.

It includes:

- `src/` Python modules
- `src/static/` browser UI files
- `tests/` regression tests
- `prompts/` existing AI prompt templates
- `requirements.txt`
- `config.yaml`
- `.env.example`
- empty `data/` and `logs/` folders

It excludes:

- `.env`
- SQLite databases
- generated `.eml` draft files
- generated CSV worklists
- logs
- virtual environments
- Python caches
- live business/customer/contact data

The source still contains Fueling Curiosity and outreach-specific names. That is expected. Codex should use this code as the working base and replace the domain model over time.

## Suggested First Codex Prompt

```text
Read docs/CODEX_ADAPTATION_BRIEF.md, docs/SOURCE_CODE_NOTES.md, docs/DATA_MODEL.md, and docs/PORTING_ROADMAP.md. Then inspect source-outreach-engine/src, source-outreach-engine/tests, source-outreach-engine/prompts, source-outreach-engine/config.yaml, and source-outreach-engine/README.md. Do not edit yet. Explain the current app architecture and propose the safest first porting milestone.
```

