"""Keeps the local store in step with GitHub and serves PRs for a period.

A repo's sync state records `covered_since`: every PR updated at or after that instant is stored.
- Covered and fresh (younger than the TTL): answer from SQLite, no GitHub call.
- Covered but stale: fetch only PRs updated since the last sync (a few minutes of overlap).
- Not covered (an older period): fetch back to the period's start.
Concurrent requests for one repo share a lock, so a burst of requests triggers one fetch.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .domain import PullRequest
from .github import GitHubClient
from .metrics import Period
from .store import Store, SyncState

OVERLAP = timedelta(minutes=5)


@dataclass
class PeriodData:
    pull_requests: list[PullRequest]
    synced_at: datetime
    from_cache: bool
    warnings: list[str] = field(default_factory=list)


class SyncService:
    def __init__(self, store: Store, github: GitHubClient, ttl: timedelta, max_prs: int):
        self._store = store
        self._github = github
        self._ttl = ttl
        self._max_prs = max_prs
        self._locks: dict[str, asyncio.Lock] = {}

    async def pull_requests_for(self, owner: str, name: str, period: Period) -> PeriodData:
        repo = f"{owner}/{name}".lower()
        warnings: list[str] = []
        async with self._locks.setdefault(repo, asyncio.Lock()):
            state = await asyncio.to_thread(self._store.get_sync_state, repo)
            now = datetime.now(timezone.utc)
            covered = state is not None and state.covered_since <= period.since
            from_cache = covered and now - state.synced_at < self._ttl
            if not from_cache:
                fetch_from = state.synced_at - OVERLAP if covered else period.since
                result = await self._github.fetch_pull_requests(owner, name, fetch_from, self._max_prs)
                covered_since = state.covered_since if covered else period.since
                if result.truncated:
                    # Coverage only reaches as far back as we actually got.
                    covered_since = max(covered_since, result.oldest_updated_at or now)
                state = SyncState(covered_since=covered_since, synced_at=now)
                await asyncio.to_thread(self._store.save_sync, repo, result.pull_requests, state)

            if state.covered_since > period.since:
                warnings.append(
                    f"Fetch capped at {self._max_prs} PRs: only activity since "
                    f"{state.covered_since.isoformat()} is included."
                )
            prs = await asyncio.to_thread(self._store.load_pull_requests, repo, period.since, period.until)
        return PeriodData(prs, synced_at=state.synced_at, from_cache=from_cache, warnings=warnings)
