from insights.evidence import resolve, verify

DOC = {
    "summary": {"median_hours_to_first_review": 6.0, "prs_opened": 5, "top_reviewer_share": None},
    "reviewers": [{"login": "alice", "reviews": 2}, {"login": "bob-x", "reviews": 1}],
    "weekly": [{"prs_opened": 3}],
}


def test_resolves_supported_paths():
    assert resolve(DOC, "summary.median_hours_to_first_review") == 6.0
    assert resolve(DOC, "reviewers[1].reviews") == 1
    assert resolve(DOC, "reviewers[login=bob-x].reviews") == 1
    assert resolve(DOC, "weekly[0].prs_opened") == 3


def test_bad_paths_resolve_to_nothing():
    for path in ["summary.nope", "reviewers[9].reviews", "reviewers[login=zed].reviews", "reviewers.reviews",
                 "summary", "__class__", "summary..x", "reviewers[-1].reviews", ""]:
        assert verify(DOC, path, 1)[0] is False, path


def test_numbers_must_match_within_rounding():
    assert verify(DOC, "summary.median_hours_to_first_review", 6.04) == (True, 6.0)
    assert verify(DOC, "summary.median_hours_to_first_review", 6.5)[0] is False
    assert verify(DOC, "summary.prs_opened", 5)[0] is True
    assert verify(DOC, "summary.top_reviewer_share", 0)[0] is False  # null is not zero
    assert verify(DOC, "summary.prs_opened", float("nan"))[0] is False
