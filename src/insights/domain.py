from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class Review:
    review_id: int
    author: str
    author_is_bot: bool
    state: str  # APPROVED | CHANGES_REQUESTED | COMMENTED | DISMISSED
    submitted_at: datetime


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    author: str
    author_is_bot: bool
    created_at: datetime
    updated_at: datetime
    merged_at: datetime | None
    closed_at: datetime | None
    additions: int
    deletions: int
    reviews: tuple[Review, ...] = field(default_factory=tuple)
    reviews_truncated: bool = False  # GitHub returned only the first page of reviews
