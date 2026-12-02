# AI usage

## Tools and purpose
- ChatGPT: interpreted the assessment and drafted a detailed implementation brief (design, schema, API contract, test list, phase plan). <!-- candidate: verify -->
- Claude Code (Claude Opus 5.5): read that brief plus a screenshot of the assessment, then wrote all code, tests and docs in this repo phase by phase, ran the tests and a manual curl smoke test. Commits carry a Co-Authored-By trailer.

## Key prompts (Claude Code)
- "Read the entire attached implementation brief and original assessment carefully ... First, explain your understanding of the requirements and proposed architecture. Do not start the timed implementation until I confirm." + "do it one by one"
- "create a folder and start implementing and this photo has all details of the assignment" (assessment screenshot)
- "Next" after each phase explanation; then chose "Docs and review" before the monthly summary.
- "have you build the complete thing or not?" then "build the not build part": Claude added the monthly summary and env-based production config.
- "Build them anyway" (after Claude recommended skipping them per the brief): Claude added large-amount flags, per-firm rate limiting and CSV export.
- Supplied an external verification pack (synthetic two-tenant fixtures + black-box HTTP acceptance suite) with "check using these accordingly".

## Candidate decisions and review
- Required step-by-step phases with an explanation and a pause after each one, instead of one large code dump.
- Asked directly whether the build was complete, then had the missing monthly summary and production config built.
- Overrode the brief's "explicitly skip" list to include flags, rate limiting and CSV export.
- Provided the independent verification pack that exposed a real concurrency bug (below).

## Bug found by the external acceptance suite (real, fixed)
- Against the running server, 2 of 7 acceptance tests failed: concurrent HTTP requests got 500 (`sqlite3.ProgrammingError`: FastAPI opened, used and closed a request's connection on different worker threads). In-process TestClient tests had not caught it. Ledger data stayed consistent (per-row transactions), but clients could get a 500 for a committed write.
- Fix: `check_same_thread=False` in `db.connect` (one connection per request, never used concurrently). A regression test was written first and confirmed failing before the fix.
- Supplied an external verification pack, an adversarial scenario list and a 100k-row dataset; reviewed Claude's dataset report against the dataset and caught three reporting errors (10 uncounted replacement posts, 20 uncounted reader 403s, a wrong concurrency ledger-effect description), and flagged that NaN-token bodies return 200 with row-level rejection rather than 422, and that persisted rows needed a direct database count.

## Things the AI caught or changed itself (not candidate corrections)
- Used `[0-9]` instead of `\d` in amount/date regexes (Python's `\d` also matches non-ASCII digits).
- Used `ON CONFLICT (tenant_id, client_ref) DO NOTHING` for client registration instead of `INSERT OR IGNORE`, so unrelated constraint failures still raise.
- Its first CSV formula-injection test used `@REV` as an ID; the API correctly rejected it (IDs cannot contain `@`), so the test was fixed to use `-REV`.
- Its first smoke-test script tried to stop the server by killing every python.exe; the Claude Code permission check blocked it, and it was redone to stop only the started process ID.

## Verification
- External pack: `verify_fixture_math.py` OK (20 balance snapshots, 4 monthly summaries). `test_acceptance.py` against `python -m app.dev` with `LEDGER_TEST_SUMMARY=1`: 5 passed / 2 failed before the fix; 7/7 passed on two consecutive runs after it, with zero 5xx responses in the server log.
- Added internal tests suggested by the pack: lock-timeout 503 + safe retry, mid-batch crash keeps committed rows and retry recovers, restart keeps data and idempotency, PRAGMA foreign_keys/WAL on real connections.
- `python -m pytest -q`: 162 passed (Python 3.11.9, Windows). Concurrency and reversal race tests were re-run 5x each, all passed.
- Env config started for real via `uvicorn --factory app.config:create_app_from_env`: health 200, configured key accepted, wrong key 401.
- Manual smoke test against `python -m app.dev` via curl: 401 without key, mixed batch 2 created/1 rejected, retry 2 duplicates, balances 8025/10025 on 01-11/01-10, tenant B 404, support 403 on balance, transfer reversal 201, /docs 200.
- Known warning: Starlette deprecation warning about httpx in TestClient (tests still pass).
