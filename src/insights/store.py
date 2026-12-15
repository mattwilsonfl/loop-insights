"""SQLite persistence: synced GitHub data, generated narratives, and the daily LLM call budget.

All methods are synchronous; callers run them in a worker thread so the event loop never blocks.
Each call opens its own connection, which keeps the store safe to use from any thread.
"""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .domain import PullRequest, Review

SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS pull_requests (
    repo TEXT NOT NULL, number INTEGER NOT NULL,
    author TEXT NOT NULL, author_is_bot INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, merged_at TEXT, closed_at TEXT,
    additions INTEGER NOT NULL, deletions INTEGER NOT NULL, reviews_truncated INTEGER NOT NULL,
    PRIMARY KEY (repo, number)
);
CREATE INDEX IF NOT EXISTS pr_by_updated ON pull_requests (repo, updated_at);
CREATE TABLE IF NOT EXISTS reviews (
    repo TEXT NOT NULL, review_id INTEGER NOT NULL, pr_number INTEGER NOT NULL,
    author TEXT NOT NULL, author_is_bot INTEGER NOT NULL, state TEXT NOT NULL, submitted_at TEXT NOT NULL,
    PRIMARY KEY (repo, review_id)
);
CREATE INDEX IF NOT EXISTS review_by_pr ON reviews (repo, pr_number);
CREATE TABLE IF NOT EXISTS sync_state (
    repo TEXT PRIMARY KEY, covered_since TEXT NOT NULL, synced_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS narratives (
    cache_key TEXT PRIMARY KEY, created_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_usage (
    day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class SyncState:
    covered_since: datetime  # every PR updated at or after this instant is stored
    synced_at: datetime


class Store:
    def __init__(self, path: str):
        self._path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self._path, timeout=10)
        try:
            with db:  # commits on success, rolls back on error
                yield db
        finally:
            db.close()

    # --- GitHub data -------------------------------------------------------------------

    def get_sync_state(self, repo: str) -> SyncState | None:
        with self._connect() as db:
            row = db.execute("SELECT covered_since, synced_at FROM sync_state WHERE repo = ?", (repo,)).fetchone()
        return SyncState(datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1])) if row else None

    def save_sync(self, repo: str, prs: list[PullRequest], state: SyncState) -> None:
        with self._connect() as db:
            db.executemany(
                "INSERT OR REPLACE INTO pull_requests VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (repo, pr.number, pr.author, pr.author_is_bot, pr.created_at.isoformat(),
                     pr.updated_at.isoformat(), _iso(pr.merged_at), _iso(pr.closed_at),
                     pr.additions, pr.deletions, pr.reviews_truncated)
                    for pr in prs
                ],
            )
            # A re-fetched PR carries its full review list: replace, so dismissed/edited reviews stay correct.
            db.executemany("DELETE FROM reviews WHERE repo = ? AND pr_number = ?", [(repo, pr.number) for pr in prs])
            db.executemany(
                "INSERT OR REPLACE INTO reviews VALUES (?,?,?,?,?,?,?)",
                [
                    (repo, r.review_id, pr.number, r.author, r.author_is_bot, r.state, r.submitted_at.isoformat())
                    for pr in prs for r in pr.reviews
                ],
            )
            db.execute(
                "INSERT OR REPLACE INTO sync_state VALUES (?,?,?)",
                (repo, state.covered_since.isoformat(), state.synced_at.isoformat()),
            )

    def load_pull_requests(self, repo: str, active_since: datetime, created_before: datetime) -> list[PullRequest]:
        """PRs created before `created_before` with any activity at or after `active_since`."""
        with self._connect() as db:
            pr_rows = db.execute(
                "SELECT number, author, author_is_bot, created_at, updated_at, merged_at, closed_at, "
                "additions, deletions, reviews_truncated FROM pull_requests "
                "WHERE repo = ? AND updated_at >= ? AND created_at < ? ORDER BY number",
                (repo, active_since.isoformat(), created_before.isoformat()),
            ).fetchall()
            review_rows = db.execute(
                "SELECT r.pr_number, r.review_id, r.author, r.author_is_bot, r.state, r.submitted_at "
                "FROM reviews r JOIN pull_requests p ON p.repo = r.repo AND p.number = r.pr_number "
                "WHERE r.repo = ? AND p.updated_at >= ? AND p.created_at < ? ORDER BY r.submitted_at",
                (repo, active_since.isoformat(), created_before.isoformat()),
            ).fetchall()
        by_pr: dict[int, list[Review]] = {}
        for pr_number, review_id, author, is_bot, state, submitted_at in review_rows:
            by_pr.setdefault(pr_number, []).append(
                Review(review_id, author, bool(is_bot), state, datetime.fromisoformat(submitted_at))
            )
        return [
            PullRequest(
                number=n, author=a, author_is_bot=bool(bot), created_at=datetime.fromisoformat(c),
                updated_at=datetime.fromisoformat(u), merged_at=_dt(m), closed_at=_dt(cl),
                additions=add, deletions=dele, reviews=tuple(by_pr.get(n, ())), reviews_truncated=bool(trunc),
            )
            for n, a, bot, c, u, m, cl, add, dele, trunc in pr_rows
        ]

    # --- Narratives and LLM budget -------------------------------------------------------

    def get_narrative(self, cache_key: str) -> dict | None:
        with self._connect() as db:
            row = db.execute("SELECT body FROM narratives WHERE cache_key = ?", (cache_key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put_narrative(self, cache_key: str, body: dict, created_at: datetime) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO narratives VALUES (?,?,?)", (cache_key, created_at.isoformat(), json.dumps(body))
            )

    def reserve_llm_call(self, day: date, limit: int) -> bool:
        """Atomically count one call against today's cap. False when the cap is reached."""
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO llm_usage (day) VALUES (?)", (day.isoformat(),))
            cursor = db.execute(
                "UPDATE llm_usage SET calls = calls + 1 WHERE day = ? AND calls < ?", (day.isoformat(), limit)
            )
            return cursor.rowcount == 1

    def record_llm_tokens(self, day: date, input_tokens: int, output_tokens: int) -> None:
        with self._connect() as db:
            db.execute(
                "UPDATE llm_usage SET input_tokens = input_tokens + ?, output_tokens = output_tokens + ? WHERE day = ?",
                (input_tokens, output_tokens, day.isoformat()),
            )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
