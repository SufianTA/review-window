"""Measure the first human review on a bounded sample of public pull requests."""
import argparse
from datetime import datetime
import json
import re
from statistics import median
import sys
import urllib.request


def get(path):
    """Read only the public API. No credentials, cookies, or local Git config."""
    req = urllib.request.Request("https://api.github.com/repos/" + path,
                                 headers={"User-Agent": "review-window/0.1",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


def fetch(repository, limit=10, read=get):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repository):
        raise ValueError("expected owner/repository")
    if not 1 <= limit <= 30:
        raise ValueError("limit must be 1 to 30")
    pulls = read(f"{repository}/pulls?state=all&sort=created&direction=desc&per_page={limit}")
    for pr in pulls:
        if pr.get("draft"):
            continue
        reviews = []
        for page in range(1, 11):
            items = read(f"{repository}/pulls/{int(pr['number'])}/reviews?per_page=100&page={page}")
            reviews.extend(items)
            if len(items) < 100:
                break
        else:
            raise ValueError(f"review pagination incomplete on #{pr['number']}")
        yield {"pr": pr, "reviews": reviews}


def timestamp(text):
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamps require a time zone")
    return dt


def first_review(pr, reviews):
    author = pr.get("user") or {}
    start = timestamp(pr["created_at"])
    closed = timestamp(pr["closed_at"]) if pr.get("closed_at") else None
    times = []
    for review in reviews:
        user = review.get("user") or {}
        login = user.get("login", "").lower()
        if (user.get("type") != "User" or not login or login.endswith("[bot]")
                or login == author.get("login", "").lower()):
            continue
        if review["state"] not in {"APPROVED", "COMMENTED", "CHANGES_REQUESTED", "DISMISSED"}:
            continue
        if not review.get("submitted_at"):
            continue
        when = timestamp(review["submitted_at"])
        if when >= start and (closed is None or when <= closed):
            times.append(when)
    hours = (min(times) - start).total_seconds() / 3600 if times else None
    return {"pr": pr["html_url"], "hours": hours,
            "outcome": "reviewed" if times else ("closed_without_review" if closed else "waiting")}


def summarize(pairs):
    rows = [first_review(pair["pr"], pair["reviews"]) for pair in pairs
            if not pair["pr"].get("draft")]
    hours = [r["hours"] for r in rows if r["hours"] is not None]
    return {"eligible": len(rows), "reviewed": len(hours),
            "waiting": sum(r["outcome"] == "waiting" for r in rows),
            "closed_without_review": sum(r["outcome"] == "closed_without_review" for r in rows),
            "median_hours_among_reviewed": round(median(hours), 3) if hours else None,
            "pulls": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("repository", nargs="?")
    source.add_argument("--replay", type=argparse.FileType("r", encoding="utf-8"))
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    try:
        pairs = json.load(args.replay) if args.replay else fetch(args.repository, args.limit)
        print(json.dumps(summarize(pairs), indent=2, allow_nan=False))
    except (KeyError, TypeError, ValueError, OSError, AttributeError, OverflowError) as exc:
        print(f"Review sample incomplete: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
