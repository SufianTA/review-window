"""Measure the first qualifying GitHub review on a bounded sample of public pull requests."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
from http.client import HTTPException
from math import isfinite
import json
import re
from statistics import median
import sys
import urllib.request


def get(path):
    """Read only the public API. No credentials, cookies, or local Git config."""
    req = urllib.request.Request("https://api.github.com/repos/" + path,
                                 headers={"User-Agent": "review-window/0.11.1",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


def _review_links(review, field, relation):
    """An export may retain either or both representations from GitHub."""
    nested = (review.get("_links") or {}).get(relation) or {}
    for link in (review.get(field), nested.get("href")):
        if link is not None:
            yield link


def _review_permalinks(review):
    for link in _review_links(review, "html_url", "html"):
        match = re.fullmatch(r"https?://github\.com/[^#]+#pullrequestreview-([0-9]+)",
                             link.strip(), re.IGNORECASE)
        if match:
            yield match


def _review_id(review):
    review_id = review.get("id")
    if review_id is None:
        match = next(_review_permalinks(review), None)
        if not match:
            return
        review_id = match.group(1)
    # A raw export can preserve only the link or serialize the ID as text.
    if type(review_id) is int:
        review_id = str(review_id)
    return review_id


def _check_review_id(review, seen_ids, location):
    review_id = _review_id(review)
    if review_id is None:
        return
    # JSON booleans are not numeric IDs, even though True == 1 in Python.
    key = (type(review_id), review_id)
    if key in seen_ids:
        raise ValueError(f"duplicate review ID on {location}")
    seen_ids.add(key)


def fetch(repository, limit=10, read=get):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repository):
        raise ValueError("expected owner/repository")
    if not 1 <= limit <= 30:
        raise ValueError("limit must be 1 to 30")
    pulls = read(f"{repository}/pulls?state=all&sort=created&direction=desc&per_page={limit}")
    if not isinstance(pulls, list):
        raise ValueError("expected a list of pull requests")
    seen_numbers = set()
    for pr in pulls:
        if pr.get("draft"):
            continue
        number = pr.get("number")
        if type(number) is not int or number < 1:
            raise ValueError("expected a positive integer pull request number")
        if number in seen_numbers:
            raise ValueError(f"duplicate pull request #{number}")
        seen_numbers.add(number)
        reviews = []
        seen_ids = set()
        for page in range(1, 12):
            items = read(f"{repository}/pulls/{number}/reviews?per_page=100&page={page}")
            if not isinstance(items, list):
                raise ValueError(f"expected a list of reviews on #{pr['number']}, page {page}")
            if page == 11 and items:
                raise ValueError(f"more than 1000 reviews on #{pr['number']}")
            # Overlapping pages can hide missing reviews. Do not silently deduplicate.
            for item in items:
                _check_review_id(item, seen_ids, f"#{pr['number']}, page {page}")
            reviews.extend(items)
            if len(items) < 100:
                break
        yield {"pr": pr, "reviews": reviews}


def timestamp(text):
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamps require a time zone")
    return dt


def _check_review_links(review, pr_url):
    # Raw exports can omit the API parent or mix fields from different PRs.
    # Two pull requests can share a commit, so a matching SHA is insufficient.
    key = _pull_key(pr_url)
    for parent in _review_links(review, "pull_request_url", "pull_request"):
        if _pull_key(parent) != key:
            raise ValueError(f"review belongs to a different pull request: {pr_url}")

    review_id = review.get("id")
    for match in _review_permalinks(review):
        if _pull_key(match.group(0)) != key:
            raise ValueError(f"review belongs to a different pull request: {pr_url}")
        if review_id is not None and str(review_id) != match.group(1):
            raise ValueError(f"review ID conflicts with its permalink: {pr_url}")
        review_id = match.group(1)


def _account_id(user):
    """Compare GitHub account IDs across numeric and text exports."""
    value = user.get("id")
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return value
    return None


def _eligible(pr, reviews):
    author = pr.get("user") or {}
    author_id = _account_id(author)
    start = timestamp(pr["created_at"])
    closed = timestamp(pr["closed_at"]) if pr.get("closed_at") else None
    seen_ids = set()
    for review in reviews:
        _check_review_id(review, seen_ids, pr["html_url"])
        user = review.get("user") or {}
        login = (user.get("login") or "").lower()
        reviewer_id = _account_id(user)
        if author_id is not None and reviewer_id is not None:
            same_user = author_id == reviewer_id
        else:
            same_user = login == (author.get("login") or "").lower()
        if user.get("type") != "User" or not login or login.endswith("[bot]") or same_user:
            continue
        if review["state"] not in {"APPROVED", "COMMENTED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        if not review.get("submitted_at"):
            continue
        _check_review_links(review, pr["html_url"])
        when = timestamp(review["submitted_at"])
        if when >= start and (closed is None or when <= closed):
            yield when, review


def _window(pr, reviews):
    first = min((when for when, _ in _eligible(pr, reviews)), default=None)
    return {"html_url": pr["html_url"], "created_at": pr["created_at"],
            "closed_at": pr.get("closed_at"),
            "first_review_at": first.isoformat() if first else None}


def windows(pairs):
    """Count each non-draft pull once, including direct calls from Python."""
    yield from _unique_windows(pairs, set())


def _unique_windows(pairs, seen, location=""):
    for row in _windows(pairs):
        _record_pull(row["html_url"], seen, location)
        yield row


def _record_pull(url, seen, location=""):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("missing pull request URL")
    key = _pull_key(url)
    if key in seen:
        raise ValueError(f"duplicate pull request{location}: {url}")
    seen.add(key)


def _windows(pairs):
    if isinstance(pairs, dict):
        if pairs.get("format") != "review-window/v1" or not isinstance(pairs.get("windows"), list):
            raise ValueError("unknown sample format")
        for row in pairs["windows"]:
            yield {key: row[key] for key in ("html_url", "created_at", "closed_at", "first_review_at")}
    else:
        for pair in pairs:
            if not pair["pr"].get("draft"):
                if not isinstance(pair["reviews"], (list, tuple)):
                    raise ValueError("expected a list of reviews in the sample")
                yield _window(pair["pr"], pair["reviews"])


def compact(pairs):
    """Keep only the first eligible event, with no review content or user objects."""
    rows = list(windows(pairs))
    for row in rows:
        # A historical cutoff may hide malformed future events in the report.
        _outcome(row)
    return {"format": "review-window/v1", "windows": rows}


def _outcome(pr, cutoff=None):
    if not isinstance(pr["html_url"], str) or not pr["html_url"].strip():
        raise ValueError("missing pull request URL")
    start = timestamp(pr["created_at"])
    closed = timestamp(pr["closed_at"]) if pr["closed_at"] is not None else None
    first = timestamp(pr["first_review_at"]) if pr["first_review_at"] is not None else None
    if closed and closed < start:
        raise ValueError("closure before creation")
    if first and (first < start or (closed and first > closed)):
        raise ValueError("first review outside the pull request window")
    if cutoff is not None:
        if closed and closed > cutoff:
            closed = None
        if first and first > cutoff:
            first = None
    hours = (first - start).total_seconds() / 3600 if first else None
    return {"pr": pr["html_url"], "hours": hours,
            "outcome": "reviewed" if first else ("closed_without_review" if closed else "waiting")}


def first_review(pr, reviews, *, cutoff=None):
    return _outcome(_window(pr, reviews), cutoff)


def summarize(pairs):
    rows = [_outcome(row) for row in windows(pairs)]
    hours = [r["hours"] for r in rows if r["hours"] is not None]
    return {"eligible": len(rows), "reviewed": len(hours),
            "waiting": sum(r["outcome"] == "waiting" for r in rows),
            "closed_without_review": sum(r["outcome"] == "closed_without_review" for r in rows),
            "median_hours_among_reviewed": round(median(hours), 3) if hours else None,
            "pulls": rows}


def snapshot(pairs, as_of, target_hours=24):
    """Classify first reviews at a fixed instant and rank outstanding requests."""
    cutoff = timestamp(as_of)
    if not isfinite(target_hours) or target_hours <= 0:
        raise ValueError("target hours must be finite and positive")
    counts = dict(on_time=0, reviewed_late=0, overdue=0, pending=0, closed_without_review=0)
    queue = []
    for pr in windows(pairs):
        created = timestamp(pr["created_at"])
        if created > cutoff:
            continue
        result = _outcome(pr, cutoff)
        if result["hours"] is not None:
            status = "on_time" if result["hours"] <= target_hours else "reviewed_late"
        elif result["outcome"] == "closed_without_review":
            status = "closed_without_review"
        else:
            age = (cutoff - created).total_seconds() / 3600
            status = "overdue" if age > target_hours else "pending"
            queue.append({"pr": result["pr"], "age_hours": age, "status": status})
        counts[status] += 1
    queue.sort(key=lambda row: (-row["age_hours"], row["pr"]))
    return {"as_of": cutoff.isoformat(), "target_hours": target_hours,
            "eligible": sum(counts.values()), "counts": counts, "queue": queue}


def changes(pairs, since, as_of):
    """Account for entries and exits from the first-review queue in (since, as_of]."""
    start, end = timestamp(since), timestamp(as_of)
    if start >= end:
        raise ValueError("--since must be earlier than --as-of")
    opened, reviewed, closed = [], [], []
    before = after = 0
    for row in windows(pairs):
        final = _outcome(row, end)
        created = timestamp(row["created_at"])
        if created > end:
            continue
        if created > start:
            opened.append(final["pr"])
        elif _outcome(row, start)["outcome"] == "waiting":
            before += 1
        else:
            continue

        if final["outcome"] == "reviewed":
            reviewed.append(final["pr"])
        elif final["outcome"] == "closed_without_review":
            closed.append(final["pr"])
        else:
            after += 1

    return {"since": start.isoformat(), "as_of": end.isoformat(),
            "waiting_before": before, "waiting_after": after,
            "opened": opened, "reviewed": reviewed, "closed_without_review": closed}


def _pull_key(url):
    """GitHub assigns a pull request the same number in the issue tracker."""
    url = url.strip().casefold()
    for prefix, kind in ((r"github\.com", "pull"), (r"api\.github\.com/repos", "pulls")):
        match = re.match(
            rf"https?://{prefix}/([^/?#]+/[^/?#]+)/(?:{kind}|issues)/([0-9]+)(?=[/?#]|$)",
            url,
        )
        if match:
            repo, number = match.groups()
            return f"https://github.com/{repo}/pull/{number}"
    return url


def _revision(value):
    if isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{40}", value):
        return value.lower()
    return None


def _review_link(url, review_id):
    """Build a permalink only for a canonical GitHub pull and numeric review ID."""
    if (isinstance(review_id, str) and re.fullmatch(r"[1-9][0-9]*", review_id)
            and re.fullmatch(r"https://github\.com/[\w-]+/[\w.-]+/pull/[1-9][0-9]*", url)):
        return f"{url}#pullrequestreview-{review_id}"
    return None


def head_status(pairs, *, reviewer=None, evidence=False):
    """Report observed review commits for open, non-draft requests."""
    if reviewer is not None:
        reviewer = reviewer.strip().casefold()
        if not reviewer:
            raise ValueError("--reviewer requires a login")
    counts = dict(current=0, other_commit=0, unknown=0, unreviewed=0)
    rows = []
    seen = set()
    for pair in pairs:
        pr = pair["pr"]
        if pr.get("draft") or pr.get("closed_at") or pr.get("state") == "closed":
            continue
        url = pr["html_url"]
        _record_pull(url, seen)
        if not isinstance(pair["reviews"], (list, tuple)):
            raise ValueError("expected a list of reviews in the sample")
        head = _revision((pr.get("head") or {}).get("sha"))
        # A confirmed match outweighs incomplete data. Missing revisions
        # prevent us from concluding that every review was on another commit.
        best = selected = None
        status = "unreviewed"
        for when, event in _eligible(pr, pair["reviews"]):
            if reviewer is not None and event["user"]["login"].casefold() != reviewer:
                continue
            commit = _revision(event.get("commit_id"))
            if head and head == commit:
                rank, kind = 3, "current"
            elif not head or not commit:
                rank, kind = 2, "unknown"
            else:
                rank, kind = 1, "other_commit"
            if best is None or (rank, when) > best:
                best = rank, when
                status = kind
                if evidence:
                    selected = {"commit_id": commit, "submitted_at": when.isoformat(),
                                "url": _review_link(url, _review_id(event))}
        counts[status] += 1
        row = {"pr": url, "head": head, "status": status}
        if evidence:
            row["evidence"] = selected
        rows.append(row)
    return {"counts": counts, "pulls": rows}


def _samples(paths):
    """Read all samples before reporting, so overlapping snapshots cannot skew the median."""
    if paths.count("-") > 1:
        raise ValueError("standard input can only be read once")
    for path in paths:
        with open(path, encoding="utf-8") if path != "-" else nullcontext(sys.stdin) as source:
            sample = json.load(source)
        if not isinstance(sample, (list, dict)):
            raise ValueError("expected a review sample")
        yield path, sample


def _raw_pairs(paths):
    for path, sample in _samples(paths):
        if not isinstance(sample, list):
            raise ValueError(f"--head-status needs raw PR and review data in {path}")
        yield from sample


def replay(paths):
    seen = set()
    rows = []
    for path, sample in _samples(paths):
        for row in _unique_windows(sample, seen, f" in {path}"):
            _outcome(row)
            rows.append(row)
    return {"format": "review-window/v1", "windows": rows}


def compare(before_path, after_path):
    """Compare observed outcomes. A PR missing from a page may still be open."""
    if before_path == after_path == "-":
        raise ValueError("standard input can only be read once")

    def index(path):
        return {_pull_key(row["html_url"]): row for row in replay([path])["windows"]}

    before, after = index(before_path), index(after_path)
    changed = []
    unchanged = 0
    for key, row in after.items():
        if key not in before:
            continue
        old = before[key]
        if timestamp(old["created_at"]) != timestamp(row["created_at"]):
            raise ValueError(f"conflicting creation times for {row['html_url']}")
        previous = _outcome(old)["outcome"]
        current = _outcome(row)["outcome"]
        if previous == current:
            unchanged += 1
        else:
            changed.append({"pr": row["html_url"], "before": previous, "after": current})
    return {"only_before": [r["html_url"] for k, r in before.items() if k not in after],
            "only_after": [r["html_url"] for k, r in after.items() if k not in before],
            "changed": changed, "unchanged": unchanged}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("repository", nargs="?")
    source.add_argument("--replay", metavar="FILE", action="append",
                        help="read a saved sample, repeat for disjoint sets of pull requests")
    source.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="compare first-review outcomes in two saved samples")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--as-of", help="queue cutoff, including time zone, such as 2026-05-02T12:00Z")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--since", help="report queue changes after this timestamp through --as-of or now")
    mode.add_argument("--target-hours", type=float, help="first review target, defaults to 24 in queue mode")
    parser.add_argument("--save", metavar="FILE", help="write a new, minimal replay file")
    mode.add_argument("--head-status", action="store_true",
                      help="check review commit IDs against each open PR head")
    parser.add_argument("--reviewer", metavar="LOGIN",
                        help="only count this login's reviews in --head-status")
    parser.add_argument("--evidence", action="store_true",
                        help="show the review supporting each --head-status result")
    args = parser.parse_args()
    if args.evidence and not args.head_status:
        parser.error("--evidence requires --head-status")
    if args.reviewer is not None and (not args.head_status or not args.reviewer.strip()):
        parser.error("--reviewer requires --head-status and a non-empty login")
    if args.head_status and any(x is not None for x in (args.compare, args.as_of, args.save)):
        parser.error("--head-status requires current data without --compare, --as-of or --save")
    if args.head_status and args.replay and args.limit is not None:
        parser.error("--limit applies only to a live repository")
    try:
        if args.compare is not None:
            if any(option is not None for option in
                   (args.as_of, args.since, args.limit, args.target_hours, args.save)):
                parser.error("--compare takes only two sample paths")
            print(json.dumps(compare(*args.compare), indent=2, allow_nan=False))
            return 0
        if args.replay is not None:
            pairs = _raw_pairs(args.replay) if args.head_status else replay(args.replay)
        else:
            pairs = fetch(args.repository, 10 if args.limit is None else args.limit)
            if args.save is not None:
                pairs = compact(pairs)
        cutoff = args.as_of if args.as_of is not None else datetime.now(timezone.utc).isoformat()
        if args.head_status:
            result = head_status(pairs, reviewer=args.reviewer, evidence=args.evidence)
        elif args.since is not None:
            result = changes(pairs, args.since, cutoff)
        elif args.as_of is not None or args.target_hours is not None:
            result = snapshot(pairs, cutoff, 24 if args.target_hours is None else args.target_hours)
        else:
            result = summarize(pairs)
        if args.save is not None:
            with open(args.save, "x", encoding="utf-8") as output:
                json.dump(pairs, output, indent=2, allow_nan=False)
                output.write("\n")
        print(json.dumps(result, indent=2, allow_nan=False))
    except (KeyError, TypeError, ValueError, OSError, HTTPException, AttributeError, OverflowError) as exc:
        print(f"Review sample incomplete: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
