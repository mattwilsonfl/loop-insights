import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from insights.errors import RepoNotFound, UpstreamError, UpstreamRateLimited
from insights.github import GitHubClient


def node(number: int, updated: str, reviews=()):
    return {
        "number": number, "createdAt": "2026-11-01T00:00:00Z", "updatedAt": updated,
        "mergedAt": None, "closedAt": None, "additions": 1, "deletions": 0,
        "author": {"__typename": "User", "login": "carol"},
        "reviews": {"totalCount": len(reviews), "nodes": list(reviews)},
    }


def page(nodes, has_next: bool, cursor="c1"):
    return {"data": {"repository": {"pullRequests": {
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}, "nodes": nodes}},
        "rateLimit": {"remaining": 4999, "resetAt": "2026-12-15T00:00:00Z"}}}


def client_for(handler) -> GitHubClient:
    return GitHubClient("test-token", httpx.AsyncClient(transport=httpx.MockTransport(handler)))


SINCE = datetime(2026, 11, 10, tzinfo=timezone.utc)


def test_pages_until_older_than_since_and_parses_reviews():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body["variables"]["cursor"])
        assert request.headers["Authorization"] == "Bearer test-token"
        assert str(request.url) == "https://api.github.com/graphql"
        if body["variables"]["cursor"] is None:
            reviews = [
                {"databaseId": 7, "state": "APPROVED", "submittedAt": "2026-11-20T01:00:00Z",
                 "author": {"__typename": "User", "login": "alice"}},
                {"databaseId": 8, "state": "PENDING", "submittedAt": None, "author": {"__typename": "User", "login": "bob"}},
                {"databaseId": 9, "state": "COMMENTED", "submittedAt": "2026-11-20T02:00:00Z", "author": None},
            ]
            return httpx.Response(200, json=page([node(3, "2026-11-20T03:00:00Z", reviews)], has_next=True))
        return httpx.Response(200, json=page([node(2, "2026-11-12T00:00:00Z"), node(1, "2026-11-01T00:00:00Z")],
                                             has_next=True, cursor="c2"))

    result = asyncio.run(client_for(handler).fetch_pull_requests("o", "r", SINCE, max_prs=100))
    assert calls == [None, "c1"]  # stopped at PR 1 without asking for page 3
    assert [pr.number for pr in result.pull_requests] == [3, 2]
    assert not result.truncated
    reviews = result.pull_requests[0].reviews
    assert [(r.author, r.state) for r in reviews] == [("alice", "APPROVED"), ("ghost", "COMMENTED")]


def test_cap_marks_result_truncated():
    handler = lambda _: httpx.Response(200, json=page([node(i, "2026-11-20T00:00:00Z") for i in (5, 4, 3)], True))
    result = asyncio.run(client_for(handler).fetch_pull_requests("o", "r", SINCE, max_prs=2))
    assert len(result.pull_requests) == 2 and result.truncated


def test_missing_repository():
    body = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}
    with pytest.raises(RepoNotFound):
        asyncio.run(client_for(lambda _: httpx.Response(200, json=body)).fetch_pull_requests("o", "r", SINCE, 10))


def test_rate_limit_sets_retry_after():
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(datetime.now(timezone.utc).timestamp()) + 120)}
    with pytest.raises(UpstreamRateLimited) as exc:
        asyncio.run(client_for(lambda _: httpx.Response(403, headers=headers)).fetch_pull_requests("o", "r", SINCE, 10))
    assert 100 <= exc.value.retry_after <= 121


def test_bad_token_is_an_upstream_error_without_the_token():
    with pytest.raises(UpstreamError) as exc:
        asyncio.run(client_for(lambda _: httpx.Response(401)).fetch_pull_requests("o", "r", SINCE, 10))
    assert "test-token" not in exc.value.detail
