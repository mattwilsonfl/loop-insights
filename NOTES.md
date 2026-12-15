# Submission notes

## 1. How to run it

See the README quickstart: `cp .env.example .env`, set `GITHUB_TOKEN` (and optionally `ANTHROPIC_API_KEY`), then `docker compose up --build` and open http://localhost:8000. Without Docker: `pip install -e ".[dev]"`, `uvicorn insights.main:app`, `pytest`.

## 2. Architecture and main decisions

The service is a FastAPI app with four parts, each in its own module:
- `github.py` fetches pull requests and their reviews from GitHub's GraphQL API.
- `store.py` keeps them in SQLite.
- `metrics.py` turns them into review statistics. It is a pure function, which makes it the easy part to test and to trust.
- `narrative.py` asks Claude for findings, then checks them.

`sync.py` sits between the API and GitHub. It records how far back each repository is stored and when it was last synced. A repeat query inside the TTL (15 minutes) never touches GitHub. A stale one fetches only what changed since the last sync. An older period fetches back to its start. Concurrent requests for one repo share one fetch. GraphQL was chosen over REST because one request returns 50 PRs *with* their reviews; REST needs one extra call per PR. A 30-day pull of `fastapi/fastapi` (175 PRs) took 4 requests.

The narrative endpoint is where the AI engineering is:
- **Structured output.** The model returns a Pydantic-validated schema: narrative, then findings, each with an observation, a hypothesis, a confidence score and evidence.
- **Checked evidence.** Each evidence item is a path into the metrics JSON plus the number the model read there. The server resolves every path itself and compares the numbers. A finding's confidence is scaled by the share of its evidence that matched. A finding with no matching evidence is marked unsupported and sorted last, so a hallucinated number cannot pass as support.
- **Bounded spend.** Results are cached on a hash of the exact metrics, model and prompt version, so the same question is never paid for twice. A per-key lock stops a burst of clicks from making parallel calls. A daily call cap, stored in SQLite and reserved atomically before each call, makes the worst-case bill a known number. `max_tokens` is bounded.
- **Untrusted data.** Only aggregated numbers and logins reach the model, never PR titles or bodies (prompt-injection surface). The system prompt treats all values as data.
- **Failure handling.** Refusals, truncated answers and API errors each map to a clear HTTP error. The server-side refusal fallback is on by default.

Security and robustness:
- The GitHub endpoint is a constant, and owner and repo are pattern-validated, so there is no SSRF path.
- Tokens are `SecretStr` and never logged.
- Errors are RFC 7807 problem documents that don't echo input.
- The UI writes all data with `textContent` and is served under a strict CSP.
- SQLite work runs in a worker thread, so the event loop never blocks.

**Trade-offs I chose:**
- The PR cap per sync (2,000) bounds upstream cost. When the cap is hit, the response warns that the period is only partly covered instead of silently under-counting.
- "Time to first review" counts reviews submitted at any time up to the sync, so the numbers for recent weeks can still move. The alternative, censoring at the period end, under-reports slow reviews.
- Bot accounts are excluded by default, because on many repos they dominate counts: on `fastapi/fastapi`, 66 of 127 recent PRs were bot-authored. The response always reports how many were excluded.

## 3. Next, with another day

- Store review *requests* (`ReviewRequestedEvent`) to measure how long each requested reviewer took to respond, not just first response per PR.
- Add a background refresh and webhooks, so request latency never includes a GitHub fetch.
- Run an evaluation set for the narrative: fixed metrics files with known stories (one reviewer overloaded, a slow week, no signal), scored on whether the findings name them and whether confidence is calibrated.
- Add a Bedrock client option (same prompt and schema) and Postgres instead of SQLite for multi-instance deployment.
- Paginate reviews beyond the first 100 per PR. These PRs are rare, and the response already flags them.

## 4. How AI was used

I built this with Claude Code. I set the metric, the architecture and the evidence-verification approach, and Claude Code drafted most of the implementation and tests. I reviewed every module, checked the numbers against GitHub's own search, and fixed one case where counts looked wrong. That case turned out to be bot accounts, so the exclusion is now reported in the response.
