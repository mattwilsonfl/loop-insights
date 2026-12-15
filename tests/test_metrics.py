from datetime import timedelta

from factories import T0, at, pr, review
from insights.metrics import Period, compute_review_insights

PERIOD = Period(T0, T0 + timedelta(days=14))


def sample():
    return [
        # Reviewed by alice after 2h, then bob; merged.
        pr(1, "carol", 0, merged=10, reviews=(review("alice", 2), review("bob", 5, "CHANGES_REQUESTED"))),
        # Reviewed by alice after 10h; merged.
        pr(2, "dave", 24, merged=40, reviews=(review("alice", 34),)),
        # Merged with only the author's own comment: counts as unreviewed.
        pr(3, "alice", 48, merged=50, reviews=(review("alice", 49, "COMMENTED"),)),
        # Open, never reviewed: awaiting first review.
        pr(4, "erin", 200),
        # Only a bot reviewed it: still awaiting a human review.
        pr(5, "dave", 210, reviews=(review("ci-bot", 211, bot=True),)),
        # Opened before the period, reviewed inside it: the review counts, the PR's wait does not.
        pr(6, "carol", -50, reviews=(review("bob", 30, "COMMENTED"),)),
        # Bot-authored PR: excluded from flow metrics.
        pr(7, "dependabot", 60, merged=61, bot=True),
    ]


def test_summary_numbers_add_up():
    s = compute_review_insights(sample(), PERIOD)["summary"]
    assert s["prs_opened"] == 5  # 1-5; 6 is older, 7 is a bot
    assert s["prs_merged"] == 3
    assert s["prs_merged_without_review"] == 1  # PR 3
    assert s["unreviewed_merge_rate"] == 0.333
    assert s["reviews_submitted"] == 4  # alice x2, bob x2; self-review and bot excluded
    assert s["active_reviewers"] == 2
    assert s["prs_reviewed"] == 2
    assert s["prs_awaiting_first_review"] == 2  # PRs 4 and 5 (a bot review does not count)
    assert s["median_hours_to_first_review"] == 6.0  # waits of 2h and 10h
    assert s["p90_hours_to_first_review"] == 10.0
    assert s["median_hours_to_merge"] == 10.0  # 10h, 16h, 2h
    assert s["top_reviewer_share"] == 0.5
    assert s["reviewers_covering_half"] == 1


def test_reviewer_table():
    reviewers = compute_review_insights(sample(), PERIOD)["reviewers"]
    assert [r["login"] for r in reviewers] == ["alice", "bob"]  # tie on 2 reviews, alphabetical
    alice, bob = reviewers
    assert alice == {
        "login": "alice", "reviews": 2, "approvals": 2, "changes_requested": 0, "comment_reviews": 0,
        "prs_reviewed": 2, "first_responses": 2, "share_of_reviews": 0.5,
    }
    assert bob["changes_requested"] == 1 and bob["comment_reviews"] == 1 and bob["first_responses"] == 0


def test_weekly_series_covers_every_week():
    weekly = compute_review_insights(sample(), PERIOD)["weekly"]
    assert [w["week_start"] for w in weekly] == ["2026-11-02", "2026-11-09"]
    assert weekly[0]["prs_opened"] == 3 and weekly[1]["prs_opened"] == 2
    assert sum(w["reviews_submitted"] for w in weekly) == 4
    assert weekly[1]["median_hours_to_first_review"] is None


def test_bots_can_be_included():
    result = compute_review_insights(sample(), PERIOD, include_bots=True)
    assert result["summary"]["prs_opened"] == 6
    assert result["summary"]["reviews_submitted"] == 5
    assert result["data_quality"]["bot_reviews_excluded"] == 0


def test_bot_exclusions_are_reported():
    quality = compute_review_insights(sample(), PERIOD)["data_quality"]
    assert quality["bot_prs_excluded"] == 1 and quality["bot_reviews_excluded"] == 1


def test_empty_period():
    result = compute_review_insights([], PERIOD)
    assert result["summary"]["reviews_submitted"] == 0
    assert result["summary"]["median_hours_to_first_review"] is None
    assert result["summary"]["top_reviewer_share"] is None
    assert result["reviewers"] == []


def test_period_end_is_exclusive():
    edge = [pr(1, "carol", 0, reviews=(review("alice", 14 * 24),))]  # review lands exactly at `until`
    assert compute_review_insights(edge, PERIOD)["summary"]["reviews_submitted"] == 0


def test_top_n_limits_rows_but_not_totals():
    prs = [pr(i, "carol", i, reviews=(review(f"r{i}", i + 1),)) for i in range(1, 6)]
    result = compute_review_insights(prs, PERIOD, top_n=2)
    assert len(result["reviewers"]) == 2 and result["reviewers_not_shown"] == 3
    assert result["summary"]["reviewers_covering_half"] == 3
