from datetime import datetime, timedelta, timezone

from insights.domain import PullRequest, Review

T0 = datetime(2026, 11, 2, tzinfo=timezone.utc)  # a Monday


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


_ids = iter(range(1, 1_000_000))


def review(author: str, hours: float, state: str = "APPROVED", bot: bool = False) -> Review:
    return Review(next(_ids), author, bot, state, at(hours))


def pr(number: int, author: str, created: float, *, merged: float | None = None, closed: float | None = None,
       reviews: tuple[Review, ...] = (), bot: bool = False) -> PullRequest:
    times = [created, *(r_hours(r) for r in reviews), *(t for t in (merged, closed) if t is not None)]
    return PullRequest(
        number=number, author=author, author_is_bot=bot, created_at=at(created), updated_at=at(max(times)),
        merged_at=at(merged) if merged is not None else None,
        closed_at=at(closed if closed is not None else merged) if (closed is not None or merged is not None) else None,
        additions=10, deletions=2, reviews=tuple(sorted(reviews, key=lambda r: r.submitted_at)),
    )


def r_hours(r: Review) -> float:
    return (r.submitted_at - T0).total_seconds() / 3600
