# Review Window

Suppose three pull requests open at 10 a.m. One gets a review 45 minutes later. The second is still waiting, and the third closes with no review. Reporting a median of 45 minutes hides two of the three outcomes.

Review Window prints all three counts alongside the conditional median and gives you the pull request URLs to check them.

## Run it

With Python 3.10 or newer, try the example or read the eight newest pull requests on a public repository.

```sh
python review_window.py --replay example.json
python review_window.py Power-Agent/PowerMCP --limit 8
python -m unittest -v
```

The fixture gives one reviewed, one waiting and one closed without review. The median among reviewed requests is 0.75 hours. To install the command in a virtual environment, run `python -m pip install .` and use `review-window OWNER/REPO`.

## Which revisions have a review?

A pull request can receive a review in 45 minutes and then change. To see whether a qualifying review references the head commit returned with the pull request, run:

```sh
review-window OWNER/REPO --head-status --limit 20
review-window --head-status --replay example.json
```

In the example, the first request has a review on a different commit and the second has no qualifying reviews. The closed request is omitted. The original first-review time stays the same.

| Status | Evidence for each open, non-draft request |
| --- | --- |
| `current` | At least one qualifying review references the observed head SHA. |
| `other_commit` | Every qualifying review references a different SHA. |
| `unknown` | There was a qualifying review, but no confirmed match and at least one missing or malformed SHA. |
| `unreviewed` | No qualifying review appears in the sample. |

If you reviewed an earlier commit, someone else's review can make the latest revision appear current. Add `--reviewer LOGIN` to check just one account.

```sh
review-window --head-status --reviewer rob --replay example.json
```

The filter matches a GitHub login without regard to case. It keeps the same set of pull requests. In this mode, `unreviewed` means the selected login has no qualifying review in the sample. A renamed account may no longer match saved data. The report omits reviewer names and review text.

To see why a request has a particular status, add `--evidence`:

```sh
review-window OWNER/REPO --head-status --evidence --limit 10
```

Two pull requests can point to the same commit. When replaying raw reviews, Review Window checks both the API parent (`pull_request_url`) and any GitHub review permalink (`html_url`) against the enclosing PR. If the permalink ends in `#pullrequestreview-42` and the review ID is 43, the report exits with code 2 before printing results. Check how the export joined reviews to pull requests. Samples can omit either link. Starting with 0.11.1, these checks also cover GitHub’s nested `_links.pull_request.href` and `_links.html.href`. If both forms are present, they must agree on the pull request and any review ID. An export that keeps only the nested review permalink can still provide evidence and identify duplicate reviews.

The optional `evidence` field gives the review's commit ID, submission time and GitHub permalink. For `current`, it picks the latest review on the observed head, even if a newer review references another commit. For `other_commit`, it shows the latest qualifying review. For `unknown`, it shows the latest review missing a valid commit ID, or the latest qualifying review if the PR head itself is missing. Ties use the first review encountered. An unreviewed PR has null evidence.

The link requires a canonical GitHub PR URL and a positive review ID. Starting with 0.11.0, an export can store the ID as an integer or a decimal string without leading zeros. If the ID is missing, a GitHub review permalink on the same PR can supply it. The report rebuilds the link from the PR URL and the ID. Without either source of the ID, the link is null. The bundled example omits IDs. The report never copies review bodies or author names. A permalink can identify the reviewer, so check the audience before sharing.

A comment or dismissed review can match. A match says nothing about approval or the reviewer's identity. GitHub can change between API calls. Check the reported head against the live request before acting. The output contains URLs, observed head SHAs, statuses and counts.

Offline use requires raw PR and review pairs with `pr.head.sha` and `reviews[].commit_id` for a definitive match. Keep raw data private. Compact samples deliberately omit commit IDs, so this mode rejects them and cannot be combined with historical cutoffs, comparisons or saving.

## What counts

The clock starts at creation. A review must be a submitted review by another account classified as User, excluding bot suffixes. Dismissed reviews still count as having taken place. A thread comment alone does not qualify. Service accounts that look like people can count. The self-review check compares account IDs when available, so a renamed author is still recognized. As of 0.10.4, a positive integer and its decimal string (for example, 42 and `"42"`) identify the same account across exports. If either ID is missing or invalid, the check compares logins without regard to case. If the author's account has been deleted, the self-review filter may be incomplete.

The sample is the most recent 1–30 pull requests by creation date. It excludes current drafts but includes time spent in a draft before being marked ready. The closing timestamp bounds the review window for closed requests. Reopens are not modeled separately. Open, unreviewed requests have no artificial wait of zero. Use the counts to interpret the median. A sample this small is a starting point for inspecting individual reviews.

The command reads GitHub's public REST API without a token. Each request uses one call for the list, then one or more per non-draft pull request. The live reader accepts up to 1,000 reviews per pull request, including bot reviews. If the tenth page is full, it checks one more page. An extra review or a failed or truncated request exits with status 2 instead of reporting a partial sample. A valid empty list means there were no results. An empty object or string is an invalid response and stops the report. A non-draft pull request must have a positive integer number. Repeated pull request numbers would count the same work twice, so the live reader rejects them before saving a sample. Repeated review IDs in live pages also stop the report because a moving page boundary can hide reviews. Retry the sample if that happens. Different reviews by the same account are allowed. No files are created unless you request a copy.

## Which reviews are overdue?

Version 0.2 adds an oldest-first queue. Run it on a repository or replay a saved sample at a fixed time.

```sh
review-window OWNER/REPO --limit 20 --target-hours 24
review-window --replay example.json --as-of 2026-05-02T12:00Z --target-hours 24
docker run --rm ghcr.io/sufianta/review-window:0.11.0 --replay example.json --as-of 2026-05-02T12:00Z
```

The example has one timely review, one closure without review, and one open PR waiting 26 hours. A review exactly at the deadline counts as on time. An open PR becomes overdue only after the deadline. Closed PRs with no review have a separate count.

With a target but no cutoff, the command uses the current UTC time. With a cutoff but no target it uses 24 hours. Both options use elapsed hours, including weekends. Omitting both preserves the original summary. A cutoff ignores later openings, reviews and closures within the supplied sample. It cannot reconstruct former draft states, reopens or PRs missing from the sample. Use the same saved input when comparing two cutoffs.

## Compare the same pull requests twice

Fetching twice can change the sample if another pull request opens in between. Save it once and replay it offline. Pick two cutoffs within the period the sample covers.

```sh
review-window --replay example.json --save may.json
review-window --replay may.json --as-of 2026-05-01T10:30Z
review-window --replay may.json --as-of 2026-05-02T12:00Z
```

At the first cutoff all three are waiting. At the second, one has a review, one has closed and one is overdue. For a live sample, use `review-window OWNER/REPO --save sample.json`.

The file holds each pull request URL and up to three timestamps (opened, closed and first eligible review). It omits titles, text and account records. URLs still identify the repository and pull request. The file covers the full sample even if you pass a cutoff. Existing files are left untouched. Replay accepts both this format and [raw fixtures](example.json).

## One queue across repositories

Save a sample from each project, then repeat `--replay` to see the oldest outstanding requests across both. The last command works offline.

```sh
review-window mitodl/mitxpro --limit 5 --save courses.json
review-window mitodl/ocw-studio --limit 5 --save studio.json
review-window --replay courses.json --replay studio.json --target-hours 24 --save combined.json
```

Starting with 0.10.1, raw replay checks for repeated review IDs within each pull request, just as a live fetch checks for overlapping pages. A repeated ID could make a review on an older commit appear to cover the current head. Replay exits with code 2 before saving a sample. Check the source pages for overlaps and missing records. Version 0.10.3 recognizes the same ID as a number, a string or a GitHub review permalink when the ID field is missing. Reviews without either identifier remain separate. Multiple reviews by the same person are fine.

Each pull request gets one vote in the median. Starting with 0.10.0, the Python functions `summarize`, `snapshot`, `changes`, `compact` and `windows` also raise `ValueError` for a repeated pull request. Give distinct test fixtures distinct URLs, even when they share the same timestamps.

You can mix raw fixtures and saved samples and use `-` for standard input once. A repeated pull request URL, ignoring case and surrounding spaces, stops the command with exit code 2 before it prints a report or writes a file. For github.com, a review link such as `/pull/48#pullrequestreview-123`, the Files tab and `/pull/48` all identify the same pull request. A PR copied from the issue tracker as `/issues/48` also matches `/pull/48` in that repository. The same rule covers GitHub REST links ending in `/repos/OWNER/REPO/pulls/48` or `/repos/OWNER/REPO/issues/48`. This matching is offline and assumes each input row describes a PR. The URL in the saved sample stays intact. Use separate invocations for overlapping snapshots of the same project.

## What changed between two checks?

Use one sample for both cutoffs. This counts first reviews and closures without a review separately, even when a pull request entered and left the queue between checks.

```sh
review-window --replay example.json --since 2026-05-01T10:30Z --as-of 2026-05-01T12:00Z
```

Three requests were waiting at 10:30 UTC. The first received a review at 10:45, the third closed at noon without a review, and one was still waiting. The interval excludes its start and includes its end, so adjacent intervals count each event once. Omit `--as-of` to use the current time.

The report lists URLs under `opened`, `reviewed` and `closed_without_review`. Add the number opened to `waiting_before`, then subtract the two exit counts to get `waiting_after`. The counts cover only the supplied sample. A live fetch can omit older requests, and the sample cannot reconstruct draft transitions or earlier closures of reopened requests.

## Compare two saved samples

When a busy project gets new pull requests, an older request can fall off the first page while it is still waiting. To see which outcomes actually changed, save two samples at different times and compare them offline.

```sh
review-window --compare morning.json evening.json
```

`only_before` and `only_after` list URLs that appear in just one sample. They say nothing about when a request opened or closed. For requests present in both, `changed` shows the previous and current first-review outcome and `unchanged` counts the rest. A reviewed request stays reviewed even if it later merges. A closure without review can change back to waiting if the request reopens. You cannot infer intermediate events from two observations.

Pass a saved sample or raw fixture on either side, including `-` for one input. Matching uses the same URL rules as replay. A duplicate within either sample or conflicting creation times for the same URL stops the comparison with exit code 2. To measure a time interval within one sample, use `--since` instead.
