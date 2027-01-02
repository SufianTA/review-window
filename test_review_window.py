from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
from review_window import compact, fetch, first_review, main, snapshot, summarize

PR = dict(number=1, html_url="example/1", created_at="2026-02-01T01:00:00Z",
          user={"login": "contributor"})


def review(hour=3, login="alex", kind="User", state="COMMENTED"):
    return dict(submitted_at=f"2026-02-01T{hour:02}:00:00Z", state=state,
                user=dict(login=login, type=kind))


class Reviews(unittest.TestCase):
    def test_duplicate_review_across_export_formats(self):
        from review_window import head_status
        url = "https://github.com/org/tool/pull/1"
        pr = dict(PR, html_url=url, head={"sha": "a"*40})
        link = {"html_url": url + "#pullrequestreview-42"}
        for old, new in (({"id": 42}, link), (link, link), ({"id": "42"}, {"id": 42})):
            events = [dict(review(3), commit_id="b"*40, **old),
                      dict(review(2), commit_id="a"*40, **new)]
            for report in (compact, summarize, head_status):
                with self.subTest(old=old, new=new, report=report), \
                        self.assertRaisesRegex(ValueError, "duplicate review ID"):
                    report([dict(pr=pr, reviews=events)])

    def test_distinct_review_permalinks_without_ids(self):
        url = "https://github.com/org/tool/pull/1"
        events = [dict(review(hour), html_url=url + f"#pullrequestreview-{hour}")
                  for hour in (3, 2)]
        pair = dict(pr=dict(PR, html_url=url), reviews=events)
        self.assertEqual(summarize([pair])["median_hours_among_reviewed"], 1)

    def test_duplicate_review_cannot_supply_two_commits(self):
        from review_window import head_status
        pr = dict(PR, head={"sha": "a"*40})
        pair = dict(pr=pr, reviews=[dict(review(2), id=77, commit_id="b"*40),
                                    dict(review(3), id=77, commit_id="a"*40)])
        for report in (compact, summarize, head_status):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "duplicate review ID"):
                report([pair])

    def test_duplicate_raw_review_prevents_save(self):
        pair = dict(pr=PR, reviews=[dict(review(3), id=77), dict(review(2), id=77)])
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "sample.json"
            argv = ["review-window", "--replay", "-", "--save", str(target)]
            with patch("sys.argv", argv), patch("sys.stdin", StringIO(json.dumps([pair]))), \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(main(), 2)
            self.assertIn("duplicate review ID", err.getvalue())
            self.assertEqual(out.getvalue(), "")
            self.assertFalse(target.exists())

    def test_missing_review_ids_do_not_conflict(self):
        for fields in ({}, {"id": None}):
            pair = dict(pr=PR, reviews=[dict(review(4), **fields), dict(review(2), **fields)])
            self.assertEqual(summarize([pair])["median_hours_among_reviewed"], 1)

    def test_duplicate_cannot_skew_python_summary(self):
        first = dict(PR, html_url="https://github.com/a/b/pull/1")
        other = dict(PR, html_url="https://github.com/a/b/pull/2")
        pairs = [dict(pr=first, reviews=[review(2)]),
                 dict(pr=other, reviews=[review(10)])]
        self.assertEqual(summarize(iter(pairs))["median_hours_among_reviewed"], 5)
        alias = dict(first, html_url="https://api.github.com/repos/A/b/pulls/1")
        pairs.append(dict(pr=alias, reviews=[review(2)]))
        with self.assertRaisesRegex(ValueError, "duplicate pull request"):
            summarize(iter(pairs))

    def test_overlapping_saved_windows_do_not_double_the_queue(self):
        from review_window import changes
        saved = compact([dict(pr=PR, reviews=[])])
        saved["windows"] *= 2
        for report in [compact, lambda data: snapshot(data, "2026-02-01T05:00Z"),
                       lambda data: changes(data, "2026-02-01T02:00Z", "2026-02-01T05:00Z")]:
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "duplicate pull request"):
                report(saved)

    def test_exclude_bots_self_pending_and_missing_author(self):
        ignored = [review(login="CONTRIBUTOR"), review(kind="Bot"),
                   review(login="build[bot]"), review(state="PENDING"), {"user": None}]
        self.assertIsNone(first_review(PR, ignored)["hours"])

    def test_review_order_and_cutoff(self):
        pr = dict(PR, closed_at="2026-02-01T04:00:00Z")
        self.assertEqual(first_review(pr, [review(4), review(5), review(0), review(2)])["hours"], 1)
        self.assertIsNone(first_review(pr, [review(5)])["hours"])

    def test_zero_time_and_unreviewed_work(self):
        pairs = [dict(pr=PR, reviews=[review(1)]), dict(pr=dict(PR, html_url="waiting"), reviews=[]),
                 dict(pr=dict(PR, draft=True), reviews=[review(3)]),
                 dict(pr=dict(PR, html_url="closed", closed_at=PR["created_at"]), reviews=[])]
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

    def test_replay_excludes_future_events(self):
        future = "2026-02-01T08:00:00Z"
        pairs = [dict(pr=dict(PR, closed_at=future), reviews=[review(7)]),
                 dict(pr=dict(PR, html_url="later", created_at=future), reviews=[]),
                 dict(pr=dict(PR, draft=True), reviews=[review(2)])]
        result = snapshot(pairs, "2026-02-01T00:00:00-05:00", 3)
        self.assertEqual(result["eligible"], 1)
        self.assertEqual(result["queue"], [dict(pr="example/1", age_hours=4, status="overdue")])

    def test_deadline_and_closure(self):
        cutoff = "2026-02-01T05:00Z"
        pairs = [dict(pr=dict(PR, html_url="first"), reviews=[review(3)]),
                 dict(pr=dict(PR, html_url="second"), reviews=[review(5)]),
                 dict(pr=dict(PR, html_url="closed", closed_at=cutoff), reviews=[]),
                 dict(pr=dict(PR, created_at="2026-02-01T03:00Z", html_url="new"), reviews=[]),
                 dict(pr=PR, reviews=[review(kind="Bot")])]
        result = snapshot(pairs, cutoff, 2)
        self.assertEqual(result["counts"], dict(on_time=1, reviewed_late=1, pending=1,
                                                 overdue=1, closed_without_review=1))
        self.assertEqual([row["pr"] for row in result["queue"]], ["example/1", "new"])

    def test_invalid_queue_inputs(self):
        for target in [0, -1, float("nan"), float("inf")]:
            with self.assertRaises(ValueError):
                snapshot([], "2026-02-01T05:00Z", target)
        with self.assertRaises(ValueError):
            snapshot([], "2026-02-01T05:00")

    def test_account_ids_across_json_exports(self):
        from review_window import head_status
        for author_id, reviewer_id in ((5, "5"), ("5", 5)):
            with self.subTest(author_id=author_id):
                pr = dict(PR, user={"id": author_id, "login": "new-name"}, head={"sha": "a"*40})
                own = dict(review(2, login="old-name"), commit_id="a"*40)
                own["user"]["id"] = reviewer_id
                other = dict(review(4), commit_id="b"*40)
                other["user"]["id"] = "6"
                pair = dict(pr=pr, reviews=[own, other])
                self.assertEqual(first_review(pr, [own])["outcome"], "waiting")
                self.assertEqual(summarize([pair])["median_hours_among_reviewed"], 3)
                self.assertEqual(head_status([pair])["pulls"][0]["status"], "other_commit")

    def test_boolean_is_not_account_one(self):
        pr = dict(PR, user={"id": 1, "login": "owner"})
        external = review()
        external["user"]["id"] = True
        self.assertEqual(first_review(pr, [external])["outcome"], "reviewed")

    def test_stable_identity_across_login_changes(self):
        pr = dict(PR, user={"id": 5, "login": "new-name"})
        renamed = review(login="old-name")
        renamed["user"]["id"] = 5
        self.assertEqual(first_review(pr, [renamed])["outcome"], "waiting")
        reassigned = review(login="new-name")
        reassigned["user"]["id"] = 6
        self.assertEqual(first_review(pr, [reassigned])["outcome"], "reviewed")

    def test_saved_sample_contains_only_window_fields(self):
        pair = dict(pr=dict(PR, body="secret", title="hidden", closed_at="2026-02-01T06:00Z"),
                    reviews=[review(1, kind="Bot"), review(4), review(3), review(2, login="contributor")])
        saved = compact([pair, dict(pr=dict(PR, draft=True), reviews=[])])
        self.assertEqual(saved, {"format": "review-window/v1", "windows": [{
            "html_url": "example/1", "created_at": "2026-02-01T01:00:00Z",
            "closed_at": "2026-02-01T06:00Z", "first_review_at": "2026-02-01T03:00:00+00:00"
        }]})

    def test_replay_at_earlier_cutoffs(self):
        pairs = [dict(pr=PR, reviews=[review(3)]),
                 dict(pr=dict(PR, html_url="closed", closed_at="2026-02-01T04:00Z"), reviews=[]),
                 dict(pr=dict(PR, html_url="later", created_at="2026-02-01T04:00Z"), reviews=[])]
        saved = compact(iter(pairs))
        self.assertEqual(summarize(pairs), summarize(saved))
        for hour in range(6):
            cutoff = f"2026-02-01T0{hour}:00Z"
            self.assertEqual(snapshot(saved, cutoff, 1), snapshot(pairs, cutoff, 1))

    def test_reject_inconsistent_history(self):
        for data in [
            {"format": "review-window/v2", "windows": []},
            {"format": "review-window/v1", "windows": [
                {**PR, "closed_at": None, "first_review_at": "2026-01-01T12:00Z"}]},
            {"format": "review-window/v1", "windows": [
                {**PR, "closed_at": PR["created_at"], "first_review_at": "2026-02-01T02:00Z"}]},
        ]:
            with self.assertRaises(ValueError):
                summarize(data)

    def test_save_live_sample_and_refuse_overwrite(self):
        pair = dict(pr=PR, reviews=[review(3)])
        with TemporaryDirectory() as root, redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            path = Path(root) / "saved.json"
            argv = ["review-window", "org/project", "--save", str(path), "--as-of", "2026-02-01T02:00Z"]
            with patch("sys.argv", argv), patch("review_window.fetch", return_value=[pair]):
                self.assertEqual(main(), 0)
            self.assertEqual(json.loads(output.getvalue())["counts"]["pending"], 1)
            self.assertEqual(summarize(json.loads(path.read_text())), summarize([pair]))
            before = path.read_bytes()
            with patch("sys.argv", argv), patch("review_window.fetch", return_value=[]):
                self.assertEqual(main(), 2)
            self.assertEqual(path.read_bytes(), before)

    def test_invalid_future_sample_never_saved(self):
        with TemporaryDirectory() as root, redirect_stderr(StringIO()):
            path = Path(root) / "saved.json"
            argv = ["review-window", "--replay", "-", "--save", str(path), "--as-of", "2025-01-01T00:00Z"]
            sample = compact([dict(pr=PR, reviews=[])])
            sample["windows"][0]["closed_at"] = "invalid"
            with patch("sys.argv", argv), patch("sys.stdin", StringIO(json.dumps(sample))):
                self.assertEqual(main(), 2)
            self.assertFalse(path.exists())

    def test_combine_raw_and_compact_samples_without_network(self):
        first = dict(pr=dict(PR, body="private note"), reviews=[review(2)])
        other = dict(pr=dict(PR, html_url="other/1"), reviews=[])
        with TemporaryDirectory() as root:
            raw = Path(root) / "raw.json"
            saved = Path(root) / "combined.json"
            raw.write_text(json.dumps([first]))
            args = ["review-window", "--replay", str(raw), "--replay", "-", "--save", str(saved)]
            with patch("sys.argv", args), patch("review_window.fetch") as fetch_mock, \
                    patch("sys.stdin", StringIO(json.dumps(compact([other])))), \
                    redirect_stdout(StringIO()) as output:
                self.assertEqual(main(), 0)
            fetch_mock.assert_not_called()
            self.assertEqual(json.loads(output.getvalue()), summarize([first, other]))
            self.assertEqual(json.loads(saved.read_text()), compact([first, other]))
            self.assertNotIn("private note", saved.read_text())

    def test_queue_orders_requests_across_projects(self):
        other = dict(PR, html_url="other/1", created_at="2026-02-01T00:00Z")
        with TemporaryDirectory() as root:
            paths = [Path(root) / name for name in ("first.json", "other.json")]
            for path, pr in zip(paths, [PR, other]):
                path.write_text(json.dumps([dict(pr=pr, reviews=[])]))
            args = ["review-window", "--replay", str(paths[0]), "--replay", str(paths[1]),
                    "--as-of", "2026-02-02T01:00Z"]
            with patch("sys.argv", args), redirect_stdout(StringIO()) as output:
                self.assertEqual(main(), 0)
            queue = json.loads(output.getvalue())["queue"]
            self.assertEqual([(r["pr"], r["status"]) for r in queue],
                             [("other/1", "overdue"), ("example/1", "pending")])

    def test_overlap_never_saves_a_partial_sample(self):
        with TemporaryDirectory() as root:
            raw = Path(root) / "raw.json"
            saved = Path(root) / "combined.json"
            raw.write_text(json.dumps([dict(pr=PR, reviews=[])]))
            conflicting = compact([dict(pr=PR, reviews=[review(3)])])
            args = ["review-window", "--replay", str(raw), "--replay", "-", "--save", str(saved)]
            with patch("sys.argv", args), patch("sys.stdin", StringIO(json.dumps(conflicting))), \
                    redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                self.assertEqual(main(), 2)
            self.assertIn("duplicate pull request", err.getvalue())
            self.assertFalse(saved.exists())
            self.assertEqual(out.getvalue(), "")

    def test_stdin_can_only_be_read_once(self):
        with patch("sys.argv", ["review-window", "--replay", "-", "--replay", "-"]), \
                patch("sys.stdin", StringIO("[]")), redirect_stderr(StringIO()) as err, \
                redirect_stdout(StringIO()):
            self.assertEqual(main(), 2)
        self.assertIn("standard input", err.getvalue())

    def test_github_review_links_do_not_double_count_a_pull(self):
        url = "https://github.com/Example/Project/pull/48"
        with TemporaryDirectory() as root:
            saved = Path(root) / "out.json"
            path = Path(root) / "first.json"
            path.write_text(json.dumps([dict(pr=dict(PR, html_url=url), reviews=[])]))
            for suffix in ["#pullrequestreview-123", "/files", "/changes?diff=split", "/", "?w=1"]:
                other = dict(PR, html_url=url.lower() + suffix)
                sample = compact([dict(pr=other, reviews=[review(3)])])
                args = ["review-window", "--replay", str(path), "--replay", "-", "--save", str(saved)]
                with self.subTest(suffix=suffix), patch("sys.argv", args), \
                        patch("sys.stdin", StringIO(json.dumps(sample))), \
                        redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                    self.assertEqual(main(), 2)
                    self.assertIn("duplicate pull request", err.getvalue())
                    self.assertEqual(out.getvalue(), "")
                    self.assertFalse(saved.exists())

    def test_distinct_pull_urls_are_preserved(self):
        from review_window import replay
        urls = ["https://github.com/org/one/pull/4/files", "https://github.com/org/one/pull/48",
                "https://github.com/org/two/pull/4", "https://example.org/org/one/pull/4?a",
                "https://example.org/org/one/pull/4?b"]
        rows = [dict(pr=dict(PR, html_url=url), reviews=[]) for url in urls]
        with patch("sys.stdin", StringIO(json.dumps(rows))):
            self.assertEqual(replay(["-"]), compact(rows))

    def test_review_limit_includes_last_review(self):
        pages = iter([[PR]] + [[review(kind="Bot")] * 100] * 9 +
                     [[review(kind="Bot")] * 99 + [review()], []])
        calls = []

        def read(path):
            calls.append(path)
            return next(pages)

        result = summarize(fetch("org/repo", read=read))
        self.assertEqual(result["reviewed"], 1)
        self.assertEqual(result["median_hours_among_reviewed"], 2)
        self.assertTrue(calls[-1].endswith("per_page=100&page=11"))

    def test_extra_review_rejects_the_sample(self):
        pages = iter([[PR]] + [[review()] * 100] * 10 + [[review()]])
        with self.assertRaisesRegex(ValueError, "more than 1000 reviews"):
            list(fetch("org/repo", read=lambda _: next(pages)))
        self.assertIsNone(next(pages, None))

    def test_invalid_live_pages_do_not_publish_partial_counts(self):
        for payloads in [[{}], [[PR], {}], [[PR], [review()] * 100, ""]]:
            with self.subTest(pages=len(payloads)), TemporaryDirectory() as root:
                saved = Path(root) / "partial.json"
                args = ["review-window", "org/repo", "--save", str(saved)]
                with patch("sys.argv", args), patch("urllib.request.urlopen") as urlopen, \
                        redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                    response = urlopen.return_value.__enter__.return_value
                    response.read.side_effect = [json.dumps(page).encode() for page in payloads]
                    self.assertEqual(main(), 2)
                    self.assertIn("expected a list", err.getvalue())
                    self.assertEqual(out.getvalue(), "")
                    self.assertFalse(saved.exists())

    def test_invalid_number_cannot_fetch_another_pull_requests_reviews(self):
        for number in (True, 1.9, 0, -1, "1"):
            with self.subTest(number=number):
                pages = iter([[dict(PR, number=number)], []])
                with self.assertRaisesRegex(ValueError, "pull request number"):
                    list(fetch("org/repo", read=lambda _: next(pages)))
                self.assertEqual(next(pages), [])

    def test_duplicate_live_pull_cannot_create_an_unreplayable_sample(self):
        with TemporaryDirectory() as tmp:
            saved = Path(tmp) / "sample.json"
            args = ["review-window", "org/repo", "--save", str(saved)]
            with patch("sys.argv", args), patch("urllib.request.urlopen") as urlopen, \
                    redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                response = urlopen.return_value.__enter__.return_value
                response.read.side_effect = [json.dumps([PR, PR]).encode(), b"[]", b"[]"]
                self.assertEqual(main(), 2)
                self.assertIn("duplicate pull request", err.getvalue())
                self.assertEqual(out.getvalue(), "")
                self.assertFalse(saved.exists())

    def test_empty_lists_are_valid(self):
        self.assertEqual(summarize(fetch("org/repo", read=lambda _: []))["eligible"], 0)
        pages = iter([[PR], []])
        self.assertEqual(summarize(fetch("org/repo", read=lambda _: next(pages)))["waiting"], 1)

    def test_reject_overlapping_review_pages_by_id(self):
        first = [dict(review(), id=i) for i in range(100)]
        pages = iter([[PR], first, [dict(review(), id=99)]])
        with self.assertRaisesRegex(ValueError, "duplicate review ID on #1"):
            list(fetch("org/repo", read=lambda _: next(pages)))

    def test_same_person_can_submit_multiple_reviews(self):
        pages = iter([[PR], [dict(review(4), id=11), dict(review(3), id=12)]])
        result = summarize(fetch("org/repo", read=lambda _: next(pages)))
        self.assertEqual(result["median_hours_among_reviewed"], 2)

    def test_raw_replay_does_not_treat_empty_object_as_no_reviews(self):
        from review_window import replay
        sample = json.dumps([{"pr": PR, "reviews": {}}])
        with patch("sys.stdin", StringIO(sample)), self.assertRaisesRegex(ValueError, "expected a list"):
            replay(["-"])

    def test_truncated_response_never_creates_a_sample(self):
        from http.client import IncompleteRead
        with TemporaryDirectory() as tmp:
            saved = Path(tmp) / "partial.json"
            args = ["review-window", "org/repo", "--save", str(saved)]
            with patch("sys.argv", args), patch("urllib.request.urlopen") as urlopen, \
                    redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                response = urlopen.return_value.__enter__.return_value
                response.read.side_effect = [json.dumps([PR]).encode(), IncompleteRead(b"[", 3)]
                self.assertEqual(main(), 2)
                self.assertIn("Review sample incomplete", err.getvalue())
                self.assertEqual(out.getvalue(), "")
                self.assertFalse(saved.exists())


class QueueChanges(unittest.TestCase):
    def test_open_and_leave_inside_interval(self):
        from review_window import changes
        sample = [
            dict(pr=PR, reviews=[review(3)]),
            dict(pr=dict(PR, html_url="second", closed_at="2026-02-01T02:00Z"), reviews=[]),
            dict(pr=dict(PR, html_url="third"), reviews=[]),
            dict(pr=dict(PR, html_url="future", created_at="2026-02-01T04:00Z"), reviews=[]),
        ]
        report = changes(iter(sample), "2026-02-01T00:00Z", "2026-02-01T03:00Z")
        self.assertEqual(report["waiting_before"], 0)
        self.assertEqual(report["waiting_after"], 1)
        self.assertEqual(report["opened"], ["example/1", "second", "third"])
        self.assertEqual(report["reviewed"], ["example/1"])
        self.assertEqual(report["closed_without_review"], ["second"])
        self.assertEqual(report, changes(compact(sample), "2026-02-01T00:00Z", "2026-02-01T03:00Z"))

    def test_adjacent_intervals_do_not_double_count_events(self):
        from review_window import changes
        sample = [dict(pr=dict(PR, closed_at="2026-02-01T04:00Z"), reviews=[review(3)])]
        start, middle, end = "2026-02-01T01:00Z", "2026-02-01T04:00+01:00", "2026-02-02T00:00Z"
        first, second = changes(sample, start, middle), changes(sample, middle, end)
        self.assertEqual(first["opened"], [])
        self.assertEqual(first["waiting_before"], 1)
        self.assertEqual(first["reviewed"], ["example/1"])
        self.assertEqual(second["reviewed"], [])
        self.assertEqual(second["closed_without_review"], [])
        self.assertEqual(first["waiting_after"], second["waiting_before"])

    def test_cli_changes_and_invalid_range(self):
        args = ["review-window", "--replay", "-", "--since", "2026-02-01T02:00Z", "--as-of"]
        data = json.dumps([dict(pr=PR, reviews=[review(5)])])
        with patch("sys.argv", args + ["2026-02-01T04:00Z"]), patch("sys.stdin", StringIO(data)), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(main(), 0)
            self.assertEqual(json.loads(out.getvalue())["waiting_after"], 1)
        with patch("sys.argv", args + ["2026-02-01T01:00Z"]), patch("sys.stdin", StringIO(data)), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(main(), 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("earlier", err.getvalue())


class CompareSamples(unittest.TestCase):
    def compare(self, before, after):
        with TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.json"
            old.write_text(json.dumps(before), encoding="utf-8")
            with patch("sys.argv", ["review-window", "--compare", str(old), "-"]), \
                    patch("sys.stdin", StringIO(json.dumps(after))), \
                    patch("urllib.request.urlopen", side_effect=AssertionError("offline")), \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
                self.assertEqual(main(), 0)
                return json.loads(out.getvalue())

    def test_issue_and_api_links_follow_the_same_pull(self):
        pr = dict(PR, html_url="https://github.com/Org/Project/pull/48")
        before = compact([dict(pr=pr, reviews=[])])
        for url in ("https://github.com/org/project/issues/48#issuecomment-123",
                    "https://api.github.com/repos/org/project/pulls/48",
                    "https://api.github.com/repos/org/project/issues/48?view=all"):
            with self.subTest(url=url):
                after = [dict(pr=dict(PR, html_url=url), reviews=[review()])]
                result = self.compare(before, after)
                self.assertEqual(result["only_before"], [])
                self.assertEqual(result["only_after"], [])
                self.assertEqual(result["changed"], [
                    {"pr": url, "before": "waiting", "after": "reviewed"}])

    def test_cross_endpoint_duplicate_cannot_skew_median(self):
        from review_window import replay
        urls = ["https://github.com/org/project/issues/48",
                "https://api.github.com/repos/ORG/project/pulls/48"]
        rows = [dict(pr=dict(PR, html_url=url), reviews=[]) for url in urls]
        with patch("sys.stdin", StringIO(json.dumps(rows))):
            with self.assertRaisesRegex(ValueError, "duplicate pull request"):
                replay(["-"])

    def test_review_and_comment_ids_are_not_pull_numbers(self):
        from review_window import replay
        urls = ["https://github.com/org/project/pull/48",
                "https://api.github.com/repos/org/project/issues/comments/48",
                "https://api.github.com/repos/org/project/pulls/comments/48",
                "https://github.com/org/project/issues/48-interview",
                "https://github.com/other/project/issues/48"]
        rows = [dict(pr=dict(PR, html_url=url), reviews=[]) for url in urls]
        with patch("sys.stdin", StringIO(json.dumps(rows))):
            self.assertEqual(replay(["-"]), compact(rows))

    def test_page_turnover_is_not_a_closure(self):
        before = [{"pr": dict(PR, html_url=f"url/{i}"), "reviews": []} for i in range(4)]
        after = [before[1],
                 {"pr": before[2]["pr"], "reviews": [review()]},
                 {"pr": dict(before[3]["pr"], closed_at="2026-02-01T04:00Z"), "reviews": []},
                 {"pr": dict(PR, html_url="url/4"), "reviews": []}]
        report = self.compare(compact(before), after)
        self.assertEqual(report, {
            "only_before": ["url/0"], "only_after": ["url/4"], "unchanged": 1,
            "changed": [
                {"pr": "url/2", "before": "waiting", "after": "reviewed"},
                {"pr": "url/3", "before": "waiting", "after": "closed_without_review"}]})

    def test_reopen_and_tab_change(self):
        url = "https://github.com/Org/Repo/pull/7"
        old = dict(PR, html_url=url + "/files", closed_at="2026-02-01T04:00Z")
        current = dict(PR, html_url=url.lower(), created_at="2026-01-31T20:00:00-05:00")
        report = self.compare([{"pr": old, "reviews": []}],
                              compact([{"pr": current, "reviews": []}]))
        self.assertEqual(report["changed"], [{"pr": url.lower(),
                         "before": "closed_without_review", "after": "waiting"}])

    def test_reject_conflicting_identity_and_duplicates(self):
        pair = {"pr": PR, "reviews": []}
        other = dict(pair, pr=dict(PR, created_at="2026-01-01T00:00Z"))
        with TemporaryDirectory() as tmp:
            old = Path(tmp) / "old.json"
            old.write_text(json.dumps([pair]), encoding="utf-8")
            for paths, data, message in [
                    ([str(old), "-"], [other], "creation"),
                    ([str(old), "-"], [pair, pair], "duplicate"),
                    (["-", "-"], [pair], "standard input")]:
                with self.subTest(message=message), \
                        patch("sys.argv", ["review-window", "--compare", *paths]), \
                        patch("sys.stdin", StringIO(json.dumps(data))), \
                        redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                    self.assertEqual(main(), 2)
                    self.assertEqual(out.getvalue(), "")
                    self.assertIn(message, err.getvalue())


class HeadStatus(unittest.TestCase):
    def test_evidence_recovers_exported_review_ids(self):
        url = "https://github.com/Org/Tool/pull/7"
        for fields in ({"id": "42"}, {"html_url": url.lower() + "#pullrequestreview-42"}):
            with self.subTest(fields=fields):
                pair = self.pair(dict(review(4), commit_id="a"*40, **fields), html_url=url)
                row = self.report([pair], "--evidence")["pulls"][0]
                self.assertEqual(row["evidence"]["url"], url + "#pullrequestreview-42")

    def test_evidence_does_not_echo_unverified_links_or_invalid_ids(self):
        url = "https://github.com/org/tool/pull/7"
        for fields in ({"id": "0"}, {"id": "0042"}, {"id": "42 "}, {"id": "４２"},
                       {"html_url": url + "#pullrequestreview-0"},
                       {"html_url": "https://example.org/pull/7#pullrequestreview-42"}):
            with self.subTest(fields=fields):
                pair = self.pair(dict(review(4), commit_id="a"*40, **fields), html_url=url)
                self.assertIsNone(self.report([pair], "--evidence")["pulls"][0]["evidence"]["url"])

    def test_evidence_prefers_latest_matching_review_over_newer_other_commit(self):
        pair = self.pair(
            dict(review(6), id=60, commit_id="b"*40),
            dict(review(4), id=40, commit_id="A"*40, body="private",
                 html_url="https://example.invalid/private"),
            dict(review(3), id=30, commit_id="a"*40),
            dict(review(7), id=70, commit_id=None),
            html_url="https://github.com/Org/Tool/pull/2")
        report = self.report([pair], "--evidence")
        self.assertEqual(report["pulls"][0]["evidence"], {
            "commit_id": "a"*40, "submitted_at": "2026-02-01T04:00:00+00:00",
            "url": "https://github.com/Org/Tool/pull/2#pullrequestreview-40"})
        self.assertNotIn("private", json.dumps(report))
        self.assertNotIn("alex", json.dumps(report))
        self.assertNotIn("evidence", self.report([pair])["pulls"][0])

    def test_evidence_respects_reviewer_and_exclusions(self):
        pair = self.pair(dict(review(5, login="blair"), id=5, commit_id="a"*40),
                         dict(review(4, state="PENDING"), id=4, commit_id="a"*40),
                         dict(review(3), id=3, commit_id="b"*40),
                         html_url="https://github.com/org/repo/pull/3")
        row = self.report([pair], "--reviewer", "Alex", "--evidence")["pulls"][0]
        self.assertEqual(row["status"], "other_commit")
        self.assertEqual(row["evidence"]["commit_id"], "b"*40)
        self.assertTrue(row["evidence"]["url"].endswith("#pullrequestreview-3"))
        empty = self.report([pair], "--evidence", "--reviewer", "other")
        self.assertIsNone(empty["pulls"][0]["evidence"])

    def test_evidence_explains_unknown_without_inventing_a_link(self):
        pair = self.pair(dict(review(4), id=4, commit_id="b"*40),
                         dict(review(2), id=True, commit_id="short"),
                         html_url="https://github.com/org/repo/pull/3")
        row = self.report([pair], "--evidence")["pulls"][0]
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["evidence"], {"commit_id": None, "url": None,
                                           "submitted_at": "2026-02-01T02:00:00+00:00"})
        del pair["pr"]["head"]
        row = self.report([pair], "--evidence")["pulls"][0]
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["evidence"]["commit_id"], "b"*40)

    def test_evidence_requires_head_mode(self):
        with patch("sys.argv", ["review-window", "sample/repo", "--evidence"]), \
                patch("review_window.fetch") as fetch_mock, redirect_stderr(StringIO()) as err:
            with self.assertRaises(SystemExit):
                main()
            self.assertIn("--evidence requires --head-status", err.getvalue())
            fetch_mock.assert_not_called()

    def test_reviewer_distinguishes_two_revisions(self):
        pair = self.pair(dict(review(login="Alex"), commit_id="b"*40),
                         dict(review(login="Blair"), commit_id="a"*40))
        self.assertEqual(self.report([pair])["counts"]["current"], 1)
        result = self.report([pair], "--reviewer", "aLeX")
        self.assertEqual(result["counts"]["other_commit"], 1)
        self.assertNotIn("alex", json.dumps(result).lower())
        self.assertEqual(self.report([pair], "--reviewer", "blair")["counts"]["current"], 1)

    def test_reviewer_does_not_include_self_or_pending(self):
        pair = self.pair(dict(review(login="contributor"), commit_id="a"*40),
                         dict(review(state="PENDING"), commit_id="a"*40),
                         dict(review(login="other"), commit_id="a"*40))
        for login in ("alex", "contributor", "missing"):
            self.assertEqual(self.report([pair], "--reviewer", login)["counts"]["unreviewed"], 1)

    def test_reviewer_missing_revision_is_unknown(self):
        pair = self.pair(review(), dict(review(login="other"), commit_id="a"*40))
        self.assertEqual(self.report([pair], "--reviewer", "alex")["counts"]["unknown"], 1)

    def test_invalid_reviewer_flags_fail_before_fetch(self):
        for flags in (["--reviewer", "alex"], ["--head-status", "--reviewer", "  "]):
            with patch("sys.argv", ["review-window", "sample/repo", *flags]), \
                    patch("review_window.fetch") as fetch_mock, redirect_stderr(StringIO()) as err:
                with self.assertRaises(SystemExit) as exc:
                    main()
                self.assertEqual(exc.exception.code, 2)
                self.assertIn("--reviewer", err.getvalue())
                fetch_mock.assert_not_called()


    def report(self, pairs, *flags):
        with patch("sys.argv", ["review-window", "--replay", "-", "--head-status", *flags]), \
                patch("sys.stdin", StringIO(json.dumps(pairs))), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(main(), 0, err.getvalue())
            return json.loads(out.getvalue())

    def pair(self, *events, **attrs):
        return {"pr": dict(PR, head={"sha": "a"*40}, **attrs), "reviews": list(events)}

    def test_later_push_does_not_reset_first_review(self):
        pair = self.pair(dict(review(), commit_id="b"*40))
        self.assertEqual(summarize([pair])["reviewed"], 1)
        result = self.report([pair])
        self.assertEqual(result["pulls"][0]["status"], "other_commit")
        self.assertEqual(result["counts"]["other_commit"], 1)

    def test_any_matching_review_counts_and_content_is_omitted(self):
        pair = self.pair(dict(review(), commit_id="A"*40, body="private"), review(4),
                         dict(review(5), commit_id="b"*40))
        result = self.report([pair])
        self.assertEqual(result["pulls"], [{"pr": "example/1", "head": "a"*40,
                                             "status": "current"}])
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("alex", json.dumps(result))

    def test_missing_revision_is_not_evidence_of_a_push(self):
        missing_head = self.pair(dict(review(), commit_id="a"*40))
        del missing_head["pr"]["head"]
        for pair in (self.pair(review(), dict(review(), commit_id="b"*40)),
                     self.pair(dict(review(), commit_id="abcdef")), missing_head):
            self.assertEqual(self.report([pair])["counts"]["unknown"], 1)

    def test_no_historical_or_lossy_options(self):
        for flags in (["--as-of", "2027-01-01T00:00Z"], ["--save", "-"],
                      ["--since", "2026-01-01T00:00Z"], ["--target-hours", "24"]):
            with patch("sys.argv", ["review-window", "sample/repo", "--head-status", *flags]), \
                    patch("review_window.fetch") as read, redirect_stderr(StringIO()), \
                    self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 2)
            read.assert_not_called()

    def test_window_filters_and_open_only(self):
        pairs = [self.pair(review(kind="Bot"), review(login="contributor"), review(hour=0),
                           review(state="PENDING")), self.pair(draft=True),
                 self.pair(closed_at="2026-02-01T07:00:00Z")]
        self.assertEqual(self.report(pairs)["counts"],
                         {"unreviewed": 1, "current": 0, "other_commit": 0, "unknown": 0})

    def test_live_input(self):
        pair = self.pair(dict(review(state="DISMISSED"), commit_id="a"*40))
        with patch("review_window.fetch", return_value=iter([pair])), \
                patch("sys.argv", ["review-window", "sample/repo", "--head-status"]), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(main(), 0)
            self.assertEqual(json.loads(out.getvalue())["counts"]["current"], 1)

    def test_bad_input_does_not_emit_partial_report(self):
        pair = self.pair()
        for sample, reason in [(compact([pair]), "raw"), ([pair, pair], "duplicate"),
                               ([dict(pair, reviews={})], "list of reviews")]:
            with patch("sys.argv", ["review-window", "--head-status", "--replay", "-"]), \
                    patch("sys.stdin", StringIO(json.dumps(sample))), \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(main(), 2)
                self.assertIn(reason, err.getvalue())
                self.assertEqual(out.getvalue(), "")


class ReviewOwnership(unittest.TestCase):
    def sample(self, target):
        sha = "a" * 40
        pr = dict(PR, html_url="https://github.com/org/tool/pull/1", head={"sha": sha})
        event = dict(review(), commit_id=sha, id=42, pull_request_url=target)
        return [{"pr": pr, "reviews": [event]}]

    def test_same_commit_on_another_pull_cannot_supply_evidence(self):
        sample = self.sample("https://api.github.com/repos/org/tool/pulls/2")
        with patch("sys.argv", ["review-window", "--head-status", "--evidence", "--replay", "-"]), \
                patch("sys.stdin", StringIO(json.dumps(sample))), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(main(), 2)
            self.assertEqual(out.getvalue(), "")
            self.assertIn("different pull request", err.getvalue())

    def test_wrong_repository_cannot_shorten_first_review_time(self):
        with self.assertRaisesRegex(ValueError, "different pull request"):
            summarize(self.sample("https://api.github.com/repos/other/tool/pulls/1"))

    def test_equivalent_api_link_and_missing_field(self):
        for url in ("https://api.github.com/repos/ORG/Tool/pulls/1", None):
            self.assertEqual(summarize(self.sample(url))["reviewed"], 1)

    def test_permalink_alone_identifies_the_wrong_pull(self):
        sample = self.sample(None)
        event = sample[0]["reviews"][0]
        del event["pull_request_url"]
        event["html_url"] = "https://github.com/org/tool/pull/2#pullrequestreview-42"
        with self.assertRaisesRegex(ValueError, "different pull request"):
            summarize(sample)

    def test_contradictory_permalink_cannot_supply_head_evidence(self):
        sample = self.sample("https://api.github.com/repos/org/tool/pulls/1")
        for path in ("other/tool/pull/1#pullrequestreview-42",
                     "org/tool/pull/1#pullrequestreview-43"):
            sample[0]["reviews"][0]["html_url"] = "https://github.com/" + path
            with self.subTest(path=path), \
                    patch("sys.argv", ["review-window", "--head-status", "--evidence", "--replay", "-"]), \
                    patch("sys.stdin", StringIO(json.dumps(sample))), \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(main(), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("review", err.getvalue())

    def test_matching_permalink_with_and_without_numeric_id(self):
        sample = self.sample("https://api.github.com/repos/org/tool/pulls/1")
        event = sample[0]["reviews"][0]
        event["html_url"] = "https://github.com/ORG/Tool/pull/1#pullrequestreview-42"
        self.assertEqual(summarize(sample)["reviewed"], 1)
        del event["id"]
        self.assertEqual(summarize(sample)["reviewed"], 1)

    def test_nested_parent_can_contradict_a_correct_top_level_link(self):
        sample = self.sample("https://api.github.com/repos/org/tool/pulls/1")
        event = sample[0]["reviews"][0]
        event["_links"] = {"pull_request": {"href": "https://api.github.com/repos/org/tool/pulls/2"}}
        with self.assertRaisesRegex(ValueError, "different pull request"):
            summarize(sample)

    def test_nested_permalink_cannot_claim_a_shared_commit_on_another_pull(self):
        from review_window import head_status
        sample = self.sample(None)
        event = sample[0]["reviews"][0]
        event["_links"] = {"html": {"href": "https://github.com/org/tool/pull/2#pullrequestreview-42"}}
        with self.assertRaisesRegex(ValueError, "different pull request"):
            head_status(sample, evidence=True)

    def test_nested_and_flat_links_must_identify_the_same_review_without_id(self):
        sample = self.sample(None)
        event = sample[0]["reviews"][0]
        del event["id"]
        event["html_url"] = sample[0]["pr"]["html_url"] + "#pullrequestreview-42"
        event["_links"] = {"html": {"href": sample[0]["pr"]["html_url"] + "#pullrequestreview-43"}}
        with self.assertRaisesRegex(ValueError, "review ID"):
            compact(sample)

    def test_nested_links_restore_evidence_and_detect_page_overlap(self):
        from review_window import head_status
        sample = self.sample(None)
        event = sample[0]["reviews"][0]
        del event["id"], event["pull_request_url"]
        link = sample[0]["pr"]["html_url"] + "#pullrequestreview-42"
        event["_links"] = {"html": {"href": link},
                           "pull_request": {"href": "https://api.github.com/repos/ORG/tool/pulls/1"}}
        row = head_status(sample, evidence=True)["pulls"][0]
        self.assertEqual(row["evidence"]["url"], link)
        sample[0]["reviews"].append(dict(review(), id=42))
        with self.assertRaisesRegex(ValueError, "duplicate review ID"):
            summarize(sample)
