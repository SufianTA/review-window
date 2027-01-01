"""Measure the first human review on a bounded sample of public pull requests."""
import argparse
from datetime import datetime, timezone
from math import isfinite
import json
import re
from statistics import median
import sys
import urllib.request


def get(path):
    """Read only the public API. No credentials, cookies, or local Git config."""
    req = urllib.request.Request("https://api.github.com/repos/" + path,
                                 headers={"User-Agent": "review-window/0.2",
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


def first_review(pr, reviews, *, cutoff=None):
    author = pr.get("user") or {}
    start = timestamp(pr["created_at"])
    closed = timestamp(pr["closed_at"]) if pr.get("closed_at") else None
    if cutoff is not None and closed and closed > cutoff:
        closed = None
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
        if cutoff is not None and when > cutoff:
            continue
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


def snapshot(pairs, as_of, target_hours=24):
    """Classify first reviews at a fixed instant and rank outstanding requests."""
    cutoff = timestamp(as_of)
    if not isfinite(target_hours) or target_hours <= 0:
        raise ValueError("target hours must be finite and positive")
    counts = dict(on_time=0, reviewed_late=0, overdue=0, pending=0, closed_without_review=0)
    queue = []
    for pair in pairs:
        pr = pair["pr"]
        if pr.get("draft"):
            continue
        created = timestamp(pr["created_at"])
        if created > cutoff:
            continue
        result = first_review(pr, pair["reviews"], cutoff=cutoff)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("repository", nargs="?")
    source.add_argument("--replay", type=argparse.FileType("r", encoding="utf-8"))
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--as-of", help="queue cutoff, including time zone, such as 2026-05-02T12:00Z")
    parser.add_argument("--target-hours", type=float, help="first review target, defaults to 24 in queue mode")
    args = parser.parse_args()
    try:
        pairs = json.load(args.replay) if args.replay else fetch(args.repository, args.limit)
        if args.as_of is not None or args.target_hours is not None:
            cutoff = args.as_of if args.as_of is not None else datetime.now(timezone.utc).isoformat()
            result = snapshot(pairs, cutoff, 24 if args.target_hours is None else args.target_hours)
        else:
            result = summarize(pairs)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (KeyError, TypeError, ValueError, OSError, AttributeError, OverflowError) as exc:
        print(f"Review sample incomplete: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
