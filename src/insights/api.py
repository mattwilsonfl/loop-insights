from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from .errors import InvalidRequest
from .metrics import Period, compute_review_insights
from .narrative import NarrativeService
from .sync import SyncService

router = APIRouter(prefix="/api/v1")

Owner = Annotated[str, Path(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", description="GitHub user or org")]
Repo = Annotated[str, Path(pattern=r"^[A-Za-z0-9._-]{1,100}$", description="Repository name")]


@dataclass
class InsightsQuery:
    period: Period
    include_bots: bool
    top: int


def insights_query(
    request: Request,
    since: Annotated[date | None, Query(description="First day, inclusive (UTC). Default: 30 days before `until`.")] = None,
    until: Annotated[date | None, Query(description="Last day, inclusive (UTC). Default: today.")] = None,
    include_bots: Annotated[bool, Query(description="Count bot accounts as reviewers and authors.")] = False,
    top: Annotated[int, Query(ge=1, le=50, description="Reviewers to list.")] = 10,
) -> InsightsQuery:
    today = datetime.now(timezone.utc).date()
    last_day = until or today
    first_day = since or last_day - timedelta(days=29)
    max_days = request.app.state.settings.max_period_days
    if first_day > last_day:
        raise InvalidRequest("`since` must be on or before `until`.")
    if last_day > today:
        raise InvalidRequest("`until` cannot be in the future.")
    if (last_day - first_day).days + 1 > max_days:
        raise InvalidRequest(f"The period can span at most {max_days} days.")
    period = Period(
        since=datetime.combine(first_day, time.min, timezone.utc),
        until=datetime.combine(last_day + timedelta(days=1), time.min, timezone.utc),
    )
    return InsightsQuery(period, include_bots, top)


def sync_service(request: Request) -> SyncService:
    return request.app.state.sync


def narrative_service(request: Request) -> NarrativeService:
    return request.app.state.narratives


async def _insights(owner: str, repo: str, query: InsightsQuery, sync: SyncService) -> dict:
    data = await sync.pull_requests_for(owner, repo, query.period)
    insights = compute_review_insights(data.pull_requests, query.period, include_bots=query.include_bots, top_n=query.top)
    insights["repository"] = f"{owner}/{repo}"
    insights["data_quality"]["synced_at"] = data.synced_at.isoformat()
    insights["data_quality"]["served_from_cache"] = data.from_cache
    insights["data_quality"]["warnings"] = data.warnings
    return insights


@router.get("/repos/{owner}/{repo}/review-insights", summary="Review load and responsiveness for a period")
async def review_insights(
    owner: Owner, repo: Repo,
    query: Annotated[InsightsQuery, Depends(insights_query)],
    sync: Annotated[SyncService, Depends(sync_service)],
) -> dict:
    return await _insights(owner, repo, query, sync)


@router.get(
    "/repos/{owner}/{repo}/review-insights/narrative",
    summary="LLM narrative over the same metrics, with a verified evidence chain",
)
async def review_narrative(
    owner: Owner, repo: Repo,
    query: Annotated[InsightsQuery, Depends(insights_query)],
    sync: Annotated[SyncService, Depends(sync_service)],
    narratives: Annotated[NarrativeService, Depends(narrative_service)],
) -> dict:
    insights = await _insights(owner, repo, query, sync)
    # The narrative is keyed on the numbers only, so sync bookkeeping must not change the cache key.
    metrics = {k: v for k, v in insights.items() if k != "data_quality"}
    metrics["data_quality"] = {k: v for k, v in insights["data_quality"].items()
                               if k not in ("synced_at", "served_from_cache")}
    narrative = await narratives.narrative_for(metrics)
    return {"repository": insights["repository"], "period": insights["period"], **narrative, "metrics": insights}
