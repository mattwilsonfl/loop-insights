"""Sync caching, the narrative pipeline and the HTTP layer, with GitHub and the LLM faked."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from factories import pr, review
from insights.config import Settings
from insights.github import FetchResult
from insights.main import create_app
from insights.metrics import Period
from insights.narrative import LlmEvidence, LlmFinding, LlmNarrative, LlmResult, NarrativeService
from insights.store import Store
from insights.sync import SyncService

TODAY = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def recent(hours_ago: float):
    return (TODAY - timedelta(hours=hours_ago) - datetime(2026, 11, 2, tzinfo=timezone.utc)).total_seconds() / 3600


class FakeGitHub:
    def __init__(self, prs):
        self.prs = prs
        self.calls: list[datetime] = []

    async def fetch_pull_requests(self, owner, name, updated_since, max_prs):
        self.calls.append(updated_since)
        found = [p for p in self.prs if p.updated_at >= updated_since]
        return FetchResult(found, truncated=False, oldest_updated_at=None)


class FakeNarrator:
    model = "fake-model"

    def __init__(self):
        self.calls = 0

    async def narrate(self, metrics):
        self.calls += 1
        good = LlmEvidence(path="summary.reviews_submitted", value=metrics["summary"]["reviews_submitted"], note="total")
        wrong = LlmEvidence(path="summary.prs_opened", value=999, note="made up")
        return LlmResult(
            LlmNarrative(narrative="Alice carries review.", findings=[
                LlmFinding(title="Real", observation="o", hypothesis="h", confidence=0.8, evidence=[good]),
                LlmFinding(title="Half real", observation="o", hypothesis="h", confidence=0.8, evidence=[good, wrong]),
                LlmFinding(title="Invented", observation="o", hypothesis="h", confidence=0.9, evidence=[wrong]),
            ]),
            model="fake-model", input_tokens=100, output_tokens=50,
        )


@pytest.fixture
def world(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    github = FakeGitHub([
        pr(1, "carol", recent(72), merged=recent(60), reviews=(review("alice", recent(70)),)),
        pr(2, "dave", recent(48), reviews=(review("alice", recent(40)), review("bob", recent(30), "COMMENTED"))),
    ])
    narrator = FakeNarrator()
    sync = SyncService(store, github, ttl=timedelta(minutes=15), max_prs=1000)
    narratives = NarrativeService(store, narrator, daily_call_limit=2)
    settings = Settings(github_token="unused", db_path=str(tmp_path / "unused.db"))
    with TestClient(create_app(settings, sync=sync, narratives=narratives)) as client:
        yield client, github, narrator


URL = "/api/v1/repos/acme/widgets/review-insights"


def test_insights_endpoint_and_cache(world):
    client, github, _ = world
    first = client.get(URL)
    assert first.status_code == 200
    body = first.json()
    assert body["summary"]["reviews_submitted"] == 3
    assert body["reviewers"][0]["login"] == "alice"
    assert body["data_quality"]["served_from_cache"] is False

    second = client.get(URL).json()
    assert second["data_quality"]["served_from_cache"] is True
    assert len(github.calls) == 1  # the repeat query did not touch GitHub


def test_older_period_refetches_from_its_start(world):
    client, github, _ = world
    client.get(URL)
    since = (TODAY - timedelta(days=90)).date().isoformat()
    assert client.get(URL, params={"since": since}).status_code == 200
    assert len(github.calls) == 2 and github.calls[1].date().isoformat() == since


def test_validation_problems(world):
    client, _, _ = world
    future = (TODAY + timedelta(days=3)).date().isoformat()
    cases = [
        (URL, {"until": future}, 400),
        (URL, {"since": "2026-12-10", "until": "2026-12-01"}, 400),
        (URL, {"since": "2025-01-01", "until": "2026-01-01"}, 400),  # longer than the max span
        (URL, {"since": "not-a-date"}, 422),
        (URL, {"top": 0}, 422),
        ("/api/v1/repos/acme/bad%20name/review-insights", {}, 422),
        ("/api/v1/repos/-acme/widgets/review-insights", {}, 422),
    ]
    for url, params, status in cases:
        response = client.get(url, params=params)
        assert response.status_code == status, (url, params, response.text)
        assert response.headers["content-type"] == "application/problem+json"
        assert "not-a-date" not in response.text  # bad input is not echoed back


def test_narrative_verifies_evidence_and_is_cached(world):
    client, _, narrator = world
    body = client.get(URL + "/narrative").json()
    findings = {f["title"]: f for f in body["findings"]}
    assert findings["Real"]["supported"] and findings["Real"]["confidence"] == 0.8
    assert findings["Half real"]["confidence"] == 0.4  # half its evidence held
    assert not findings["Invented"]["supported"] and findings["Invented"]["confidence"] == 0.0
    assert body["findings"][-1]["title"] == "Invented"  # unsupported findings sort last
    assert body["verification"]["evidence_items"] == 4 and body["verification"]["evidence_verified"] == 2
    assert body["cached"] is False

    again = client.get(URL + "/narrative").json()
    assert again["cached"] is True and narrator.calls == 1


def test_narrative_daily_cap(world):
    client, _, narrator = world
    for days_back in (10, 20):  # two distinct periods use up the cap of 2
        since = (TODAY - timedelta(days=days_back)).date().isoformat()
        assert client.get(URL + "/narrative", params={"since": since}).status_code == 200
    capped = client.get(URL + "/narrative", params={"since": (TODAY - timedelta(days=5)).date().isoformat()})
    assert capped.status_code == 429 and int(capped.headers["Retry-After"]) > 0
    assert narrator.calls == 2
    assert client.get(URL + "/narrative", params={"since": (TODAY - timedelta(days=10)).date().isoformat()}).status_code == 200


def test_narrative_disabled_without_key(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    sync = SyncService(store, FakeGitHub([]), ttl=timedelta(minutes=15), max_prs=10)
    settings = Settings(github_token="unused", db_path=str(tmp_path / "u.db"))
    with TestClient(create_app(settings, sync=sync, narratives=NarrativeService(store, None, 5))) as client:
        response = client.get(URL + "/narrative")
    assert response.status_code == 503 and "ANTHROPIC_API_KEY" in response.json()["detail"]


def test_concurrent_requests_fetch_once(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    github = FakeGitHub([])
    sync = SyncService(store, github, ttl=timedelta(minutes=15), max_prs=10)
    period = Period(TODAY - timedelta(days=7), TODAY)

    async def burst():
        await asyncio.gather(*(sync.pull_requests_for("acme", "widgets", period) for _ in range(5)))

    asyncio.run(burst())
    assert len(github.calls) == 1
