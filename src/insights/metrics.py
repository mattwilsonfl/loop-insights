"""Review load and responsiveness over a period. Pure functions: PRs in, a JSON-ready dict out.

A "review" is a submitted review (approve, request changes, comment or later dismissed) by someone
other than the PR's author. Bot accounts are excluded unless `include_bots` is set, because
automated reviewers would otherwise dominate both the leaderboard and the wait times.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median

from .domain import PullRequest, Review

DEFINITIONS = {
    "reviews_submitted": "Reviews submitted in the period by someone other than the PR author.",
    "hours_to_first_review": "Hours from PR creation to its first review, for PRs opened in the period "
                             "that have been reviewed (as of the data's sync time).",
    "prs_awaiting_first_review": "PRs opened in the period, still open, with no review yet.",
    "prs_merged_without_review": "PRs merged in the period with no review submitted before the merge.",
    "hours_to_merge": "Hours from creation to merge, for PRs merged in the period.",
    "top_reviewer_share": "Share of all reviews in the period submitted by the busiest reviewer.",
    "reviewers_covering_half": "Fewest reviewers who together submitted at least half of the reviews.",
    "first_responses": "PRs opened in the period on which this reviewer submitted the first review.",
    "bot_prs_excluded": "Bot-authored PRs opened in the period, left out of every count unless include_bots is set.",
}


@dataclass(frozen=True)
class Period:
    since: datetime  # inclusive
    until: datetime  # exclusive

    def contains(self, moment: datetime | None) -> bool:
        return moment is not None and self.since <= moment < self.until


def compute_review_insights(
    prs: list[PullRequest], period: Period, *, include_bots: bool = False, top_n: int = 10
) -> dict:
    def counts(review: Review, pr: PullRequest) -> bool:
        return review.author != pr.author and (include_bots or not review.author_is_bot)

    humans = [pr for pr in prs if include_bots or not pr.author_is_bot]
    opened = [pr for pr in humans if period.contains(pr.created_at)]
    merged = [pr for pr in humans if period.contains(pr.merged_at)]

    period_reviews = [(pr, r) for pr in prs for r in pr.reviews if counts(r, pr) and period.contains(r.submitted_at)]
    bot_reviews_excluded = sum(
        1 for pr in prs for r in pr.reviews
        if r.author_is_bot and not include_bots and r.author != pr.author and period.contains(r.submitted_at)
    )

    first_review = {pr.number: next((r for r in pr.reviews if counts(r, pr)), None) for pr in opened}
    wait_hours = {
        pr.number: _hours(pr.created_at, first_review[pr.number].submitted_at)
        for pr in opened if first_review[pr.number] is not None
    }
    awaiting = sum(1 for pr in opened if first_review[pr.number] is None and pr.closed_at is None)
    merged_unreviewed = [
        pr for pr in merged if not any(counts(r, pr) and r.submitted_at <= pr.merged_at for r in pr.reviews)
    ]

    reviewer_table = _reviewer_table(period_reviews, first_review)
    total_reviews = len(period_reviews)

    summary = {
        "prs_opened": len(opened),
        "prs_merged": len(merged),
        "prs_merged_without_review": len(merged_unreviewed),
        "unreviewed_merge_rate": _ratio(len(merged_unreviewed), len(merged)),
        "reviews_submitted": total_reviews,
        "active_reviewers": len(reviewer_table),
        "prs_reviewed": len(wait_hours),
        "prs_awaiting_first_review": awaiting,
        "median_hours_to_first_review": _round(_median(wait_hours.values())),
        "p90_hours_to_first_review": _round(_percentile(list(wait_hours.values()), 0.9)),
        "median_hours_to_merge": _round(_median(_hours(pr.created_at, pr.merged_at) for pr in merged)),
        "top_reviewer_share": _ratio(reviewer_table[0]["reviews"], total_reviews) if reviewer_table else None,
        "reviewers_covering_half": _reviewers_covering_half([row["reviews"] for row in reviewer_table]),
    }
    for row in reviewer_table:
        row["share_of_reviews"] = _ratio(row["reviews"], total_reviews)

    return {
        "period": {"since": period.since.isoformat(), "until": period.until.isoformat()},
        "summary": summary,
        "reviewers": reviewer_table[:top_n],
        "reviewers_not_shown": max(0, len(reviewer_table) - top_n),
        "weekly": _weekly(opened, period_reviews, wait_hours, period),
        "data_quality": {
            "prs_considered": len(prs),
            "prs_with_truncated_reviews": sum(1 for pr in prs if pr.reviews_truncated),
            "bot_prs_excluded": 0 if include_bots else sum(
                1 for pr in prs if pr.author_is_bot and period.contains(pr.created_at)
            ),
            "bot_reviews_excluded": bot_reviews_excluded,
            "bots_included": include_bots,
        },
        "definitions": DEFINITIONS,
    }


def _reviewer_table(period_reviews: list[tuple[PullRequest, Review]], first_review: dict[int, Review | None]) -> list[dict]:
    stats: dict[str, Counter] = defaultdict(Counter)
    prs_reviewed: dict[str, set[int]] = defaultdict(set)
    for pr, review in period_reviews:
        stats[review.author]["reviews"] += 1
        stats[review.author][review.state] += 1
        prs_reviewed[review.author].add(pr.number)
    first_responses = Counter(r.author for r in first_review.values() if r is not None)
    rows = [
        {
            "login": login,
            "reviews": c["reviews"],
            "approvals": c["APPROVED"],
            "changes_requested": c["CHANGES_REQUESTED"],
            "comment_reviews": c["COMMENTED"],
            "prs_reviewed": len(prs_reviewed[login]),
            "first_responses": first_responses[login],
        }
        for login, c in stats.items()
    ]
    return sorted(rows, key=lambda row: (-row["reviews"], row["login"].lower()))


def _weekly(opened: list[PullRequest], period_reviews, wait_hours: dict[int, float], period: Period) -> list[dict]:
    weeks: dict[date, dict] = {}
    start = _week_start(period.since)
    while start < period.until.date():
        weeks[start] = {"week_start": start.isoformat(), "prs_opened": 0, "reviews_submitted": 0, "_waits": []}
        start += timedelta(days=7)
    for pr in opened:
        week = weeks[_week_start(pr.created_at)]
        week["prs_opened"] += 1
        if pr.number in wait_hours:
            week["_waits"].append(wait_hours[pr.number])
    for _, review in period_reviews:
        weeks[_week_start(review.submitted_at)]["reviews_submitted"] += 1
    for week in weeks.values():
        week["median_hours_to_first_review"] = _round(_median(week.pop("_waits")))
    return list(weeks.values())


def _week_start(moment: datetime | date) -> date:
    day = moment.date() if isinstance(moment, datetime) else moment
    return day - timedelta(days=day.weekday())


def _hours(start: datetime, end: datetime) -> float:
    return (end - start).total_seconds() / 3600


def _median(values) -> float | None:
    values = list(values)
    return median(values) if values else None


def _percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile: the smallest value with at least q of the data at or below it."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-int(q * 1000) * len(ordered) // 1000))  # ceil(q * n) without float drift
    return ordered[rank - 1]


def _reviewers_covering_half(review_counts: list[int]) -> int | None:
    total = sum(review_counts)
    if total == 0:
        return None
    running = 0
    for k, count in enumerate(review_counts, start=1):  # already sorted, busiest first
        running += count
        if running * 2 >= total:
            return k
    return len(review_counts)


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def _round(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None
