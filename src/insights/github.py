"""GitHub GraphQL client: fetches pull requests with their reviews, newest activity first.

GraphQL lets one request return 50 PRs *and* their reviews, instead of one REST call per PR.
The endpoint is a constant: no caller-supplied URL ever reaches the HTTP client (no SSRF path).
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from .domain import PullRequest, Review
from .errors import RepoNotFound, UpstreamError, UpstreamRateLimited

log = logging.getLogger(__name__)

GRAPHQL_URL = "https://api.github.com/graphql"
PAGE_SIZE = 50
REVIEWS_PER_PR = 100

PULL_REQUESTS_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: %d, after: $cursor, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number createdAt updatedAt mergedAt closedAt additions deletions
        author { __typename login }
        reviews(first: %d) {
          totalCount
          nodes { databaseId state submittedAt author { __typename login } }
        }
      }
    }
  }
  rateLimit { remaining resetAt }
}
""" % (PAGE_SIZE, REVIEWS_PER_PR)

GHOST = "ghost"  # GitHub's name for deleted accounts


@dataclass(frozen=True)
class FetchResult:
    pull_requests: list[PullRequest]
    truncated: bool  # stopped at the PR cap before reaching `updated_since`
    oldest_updated_at: datetime | None


def parse_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _actor(node: dict | None) -> tuple[str, bool]:
    if not node:
        return GHOST, False
    return node.get("login") or GHOST, node.get("__typename") == "Bot"


def _parse_pull_request(node: dict) -> PullRequest:
    author, author_is_bot = _actor(node.get("author"))
    reviews_block = node.get("reviews") or {"nodes": [], "totalCount": 0}
    reviews = []
    for review in reviews_block["nodes"]:
        submitted_at = parse_time(review.get("submittedAt"))
        if submitted_at is None or review.get("state") == "PENDING":
            continue  # draft reviews are invisible to everyone but their author
        login, is_bot = _actor(review.get("author"))
        reviews.append(Review(review["databaseId"], login, is_bot, review["state"], submitted_at))
    return PullRequest(
        number=node["number"],
        author=author,
        author_is_bot=author_is_bot,
        created_at=parse_time(node["createdAt"]),
        updated_at=parse_time(node["updatedAt"]),
        merged_at=parse_time(node.get("mergedAt")),
        closed_at=parse_time(node.get("closedAt")),
        additions=node.get("additions") or 0,
        deletions=node.get("deletions") or 0,
        reviews=tuple(sorted(reviews, key=lambda r: r.submitted_at)),
        reviews_truncated=reviews_block["totalCount"] > len(reviews_block["nodes"]),
    )


class GitHubClient:
    def __init__(self, token: str, http: httpx.AsyncClient):
        self._http = http
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "loop-insights",
        }

    async def fetch_pull_requests(
        self, owner: str, name: str, updated_since: datetime, max_prs: int
    ) -> FetchResult:
        """Every PR updated at or after `updated_since`, up to `max_prs` (newest first)."""
        prs: list[PullRequest] = []
        cursor: str | None = None
        while True:
            data = await self._query({"owner": owner, "name": name, "cursor": cursor})
            repository = data.get("repository")
            if repository is None:
                raise RepoNotFound(f"{owner}/{name} does not exist or is not visible to this token.")
            page = repository["pullRequests"]
            for node in page["nodes"]:
                pr = _parse_pull_request(node)
                if pr.updated_at < updated_since:
                    return FetchResult(prs, truncated=False, oldest_updated_at=_oldest(prs))
                prs.append(pr)
                if len(prs) >= max_prs:
                    log.warning("PR cap of %d reached for %s/%s", max_prs, owner, name)
                    return FetchResult(prs, truncated=page["pageInfo"]["hasNextPage"], oldest_updated_at=_oldest(prs))
            if not page["pageInfo"]["hasNextPage"]:
                return FetchResult(prs, truncated=False, oldest_updated_at=_oldest(prs))
            cursor = page["pageInfo"]["endCursor"]

    async def _query(self, variables: dict) -> dict:
        try:
            response = await self._http.post(
                GRAPHQL_URL, json={"query": PULL_REQUESTS_QUERY, "variables": variables}, headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise UpstreamError(f"Could not reach GitHub ({type(exc).__name__}).") from exc

        now = datetime.now(timezone.utc)
        if response.status_code == 401:
            raise UpstreamError("GitHub rejected the configured token (401). Check GITHUB_TOKEN.")
        if response.status_code in (403, 429) and response.headers.get("x-ratelimit-remaining") == "0":
            reset = response.headers.get("x-ratelimit-reset")
            reset_at = datetime.fromtimestamp(int(reset), timezone.utc) if reset else None
            raise UpstreamRateLimited.until(reset_at, now)
        if response.status_code != 200:
            raise UpstreamError(f"GitHub answered HTTP {response.status_code}.")

        body = response.json()
        errors = body.get("errors") or []
        if any(e.get("type") == "RATE_LIMITED" for e in errors):
            raise UpstreamRateLimited.until(None, now)
        if any(e.get("type") == "NOT_FOUND" for e in errors):
            owner, name = variables["owner"], variables["name"]
            raise RepoNotFound(f"{owner}/{name} does not exist or is not visible to this token.")
        if errors or "data" not in body:
            # Message text can echo input; log the types only.
            raise UpstreamError(f"GitHub GraphQL error: {sorted({e.get('type', 'unknown') for e in errors})}")
        return body["data"]


def _oldest(prs: list[PullRequest]) -> datetime | None:
    return min((pr.updated_at for pr in prs), default=None)
