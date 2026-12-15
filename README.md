# Review insights

A small service that reads a GitHub repository's pull requests and reviews, and answers two questions:

1. **Who carries code review, and how long do PRs wait for it?** (`/review-insights`)
2. **What is unusual about that, and why might it be?** (`/review-insights/narrative`): an LLM reads the numbers and returns findings with a root-cause hypothesis, a confidence score and an evidence chain. **The server re-checks every number in the evidence chain against the data**, and scales confidence down for evidence that doesn't match.

## 60-second quickstart

```bash
cp .env.example .env          # set GITHUB_TOKEN; ANTHROPIC_API_KEY is optional
docker compose up --build
open http://localhost:8000    # or use curl, below
```

Without Docker (Python 3.11+):

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env          # set GITHUB_TOKEN
uvicorn insights.main:app --reload
pytest                        # 23 tests; GitHub and the LLM are faked
```

`GITHUB_TOKEN` can be a fine-grained token with no permissions selected: public repository data is all it reads. GitHub's GraphQL API needs a token even for public data.

## API

```bash
curl "localhost:8000/api/v1/repos/fastapi/fastapi/review-insights?since=2026-11-16&until=2026-12-15"
curl "localhost:8000/api/v1/repos/fastapi/fastapi/review-insights/narrative?since=2026-11-16&until=2026-12-15"
```

| Parameter | Default | Meaning |
| --- | --- | --- |
| `since`, `until` | last 30 days | Calendar days in UTC, both inclusive. At most 180 days; `until` not in the future. |
| `include_bots` | `false` | Count bot accounts (Dependabot, CI apps) as authors and reviewers. |
| `top` | `10` | Reviewers to list (1–50). Totals always cover everyone. |

Errors are `application/problem+json` with the right status: 400/422 for bad input (the input is not echoed), 404 for an unknown repo, 503 with `Retry-After` when GitHub's rate limit is spent, 429 with `Retry-After` when the daily LLM cap is reached, 502 when GitHub or the LLM fails. Interactive docs: `/docs`.

## The metric and why

**Review load and responsiveness.** For the period:

- **Reviews per reviewer**, with approvals, change requests, distinct PRs and how often they were the *first* to respond.
- **Concentration:** the busiest reviewer's share, and the fewest reviewers who together do half of all reviews (a review "bus factor").
- **Wait for first review:** median and 90th percentile hours from PR opened to first review, plus PRs still waiting.
- **Merged without review**, and median hours to merge.
- **A weekly series** of the same, so changes over time are visible.

A "review" is a submitted review by someone other than the PR's author; bot accounts are excluded by default (and the response says how many were left out). Full definitions are returned in each response under `definitions`.

Why this metric: commit counts and lines changed reward volume. Review load shows something a lead can act on. It shows whether one person has become the bottleneck, whether PRs sit unreviewed, and whether code ships without a second pair of eyes. These are the planning and capacity questions that are hard to see from inside the team.

## How the numbers can be checked

Every count comes from GitHub data stored in SQLite (`data/insights.db`), and the response's `data_quality` block says how many PRs were analysed, how many bot PRs and reviews were excluded, and when the data was synced. For example, on `fastapi/fastapi` (2026-11-16 to 2026-12-15) GitHub's own search reports 127 PRs opened, and the service reports 61. The other 66 come from two bot accounts, and `data_quality.bot_prs_excluded` reports them.
