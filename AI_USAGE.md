# AI usage

## Tools and purpose
- ChatGPT: interpreted the assessment and drafted a detailed implementation brief (design, schema, API contract, test list, phase plan). <!-- candidate: verify -->
- Claude Code (Claude Opus 5.5): read that brief plus a screenshot of the assessment, then wrote all code, tests and docs in this repo phase by phase, ran the tests and a manual curl smoke test. Commits carry a Co-Authored-By trailer.

## Key prompts (Claude Code)
- "Read the entire attached implementation brief and original assessment carefully ... First, explain your understanding of the requirements and proposed architecture. Do not start the timed implementation until I confirm." + "do it one by one"
- "create a folder and start implementing and this photo has all details of the assignment" (assessment screenshot)
- "Next" after each phase explanation; at the end, chose "Docs and review" instead of adding the monthly summary.

## Candidate decisions and review
- Required step-by-step phases with an explanation and a pause after each one, instead of one large code dump.
- Chose to skip the optional monthly summary to keep time for documentation and review.
- TODO (candidate, before submitting): record what you personally read/checked/changed and why. Do not leave this line in place.

## Things the AI caught or changed itself (not candidate corrections)
- Used `[0-9]` instead of `\d` in amount/date regexes (Python's `\d` also matches non-ASCII digits).
- Used `ON CONFLICT (tenant_id, client_ref) DO NOTHING` for client registration instead of `INSERT OR IGNORE`, so unrelated constraint failures still raise.
- Its first smoke-test script tried to stop the server by killing every python.exe; the Claude Code permission check blocked it, and it was redone to stop only the started process ID.

## Verification
- `python -m pytest -q`: 106 passed (Python 3.11.9, Windows). Concurrency and reversal race tests were re-run 5x each, all passed.
- Manual smoke test against `python -m app.dev` via curl: 401 without key, mixed batch 2 created/1 rejected, retry 2 duplicates, balances 8025/10025 on 01-11/01-10, tenant B 404, support 403 on balance, transfer reversal 201, /docs 200.
- Known warning: Starlette deprecation warning about httpx in TestClient (tests still pass).
