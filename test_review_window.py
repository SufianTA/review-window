import unittest
from review_window import fetch, first_review, summarize

PR = dict(number=1, html_url="example/1", created_at="2026-02-01T01:00:00Z",
          user={"login": "contributor"})


def review(hour=3, login="alex", kind="User", state="COMMENTED"):
    return dict(submitted_at=f"2026-02-01T{hour:02}:00:00Z", state=state,
                user=dict(login=login, type=kind))


class Reviews(unittest.TestCase):
    def test_exclude_bots_self_pending_and_missing_author(self):
        ignored = [review(login="CONTRIBUTOR"), review(kind="Bot"),
                   review(login="build[bot]"), review(state="PENDING"), {"user": None}]
        self.assertIsNone(first_review(PR, ignored)["hours"])

    def test_review_order_and_cutoff(self):
        pr = dict(PR, closed_at="2026-02-01T04:00:00Z")
        self.assertEqual(first_review(pr, [review(4), review(5), review(0), review(2)])["hours"], 1)
        self.assertIsNone(first_review(pr, [review(5)])["hours"])

    def test_zero_time_and_unreviewed_work(self):
        pairs = [dict(pr=PR, reviews=[review(1)]), dict(pr=PR, reviews=[]),
                 dict(pr=dict(PR, draft=True), reviews=[review(3)]),
                 dict(pr=dict(PR, closed_at=PR["created_at"]), reviews=[])]
        result = summarize(pairs)
        self.assertEqual(result["eligible"], 3)
        self.assertEqual(result["waiting"], 1)
        self.assertEqual(result["closed_without_review"], 1)
        self.assertEqual(result["median_hours_among_reviewed"], 0)
        self.assertIsNone(summarize([])["median_hours_among_reviewed"])

    def test_review_page_two_and_skip_drafts(self):
        pages = iter([[PR, dict(PR, draft=True)], [review(kind="Bot")] * 100, [review()]])
        calls = []

        def read(path):
            calls.append(path)
            return next(pages)

        self.assertEqual(summarize(fetch("org/repo", read=read))["reviewed"], 1)
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[2].endswith("&page=2"))

    def test_reject_invalid_argument_before_network(self):
        for repo, limit in [("org/repo", 0), ("org/repo", 31), ("org/../repo", 1)]:
            with self.assertRaises(ValueError):
                list(fetch(repo, limit, read=lambda path: self.fail(path)))
