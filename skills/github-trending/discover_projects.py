#!/usr/bin/env python3
"""Discover new simulation projects and recent ecosystem activity beyond Trending."""
from __future__ import annotations

import argparse, json, os, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "_shared"))
from user_config import daily_papers_config, write_json_out


def search_repositories(query: str) -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "dailypaper-skills", "X-GitHub-Api-Version": "2022-11-28"}
    if token := (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")): headers["Authorization"] = f"Bearer {token}"
    url = "https://api.github.com/search/repositories?" + urlencode({"q": query, "sort": "stars", "order": "desc", "per_page": 10})
    try:
        with urlopen(Request(url, headers=headers), timeout=30) as resp: return json.load(resp)
    except HTTPError as err: raise RuntimeError(f"GitHub search HTTP {err.code}") from None
    except (URLError, OSError): raise RuntimeError("GitHub search connection failed") from None


def discover(queries: list[str], days: int, today: date) -> dict:
    start, end = (today - timedelta(days=days - 1)).isoformat(), today.isoformat()
    all_queries = [f"{topic} {field}:{start}..{end} fork:false archived:false" for field in ("created", "pushed") for topic in queries]

    def run_one(q: str):
        print(f"  Searching {q}", file=sys.stderr, flush=True)
        try:
            resp = search_repositories(q)
            if not isinstance(resp.get("items"), list): raise ValueError("GitHub returned no items array")
            return q, resp, None
        except (RuntimeError, ValueError, KeyError, TypeError) as err: return q, None, str(err)

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(all_queries)))) as pool:
        outcomes = list(pool.map(run_one, all_queries))

    report = {"status": "complete", "start_date": start, "end_date": end, "searches": [], "new_projects": [], "recently_updated": []}
    repos: dict[str, dict] = {}
    for q, resp, err in outcomes:
        if err is not None:
            report["searches"].append({"query": q, "status": "incomplete", "error": err}); report["status"] = "partial"; continue
        inc = resp.get("incomplete_results", False)
        report["searches"].append({"query": q, "status": "complete", "total_count": resp["total_count"], "incomplete_results": inc})
        if inc: report["status"] = "partial"
        for item in resp["items"]:
            if item.get("fork") or item.get("archived"): continue
            name = item["full_name"]
            repos.setdefault(name, {
                "repo": name, "url": item["html_url"], "description": item.get("description") or "",
                "stars": item["stargazers_count"], "created_at": item["created_at"], "pushed_at": item["pushed_at"], "matched_queries": [],
            })["matched_queries"].append(q)

    for item in sorted(repos.values(), key=lambda r: (-r["stars"], r["repo"])):
        if start <= item["created_at"][:10] <= end: report["new_projects"].append(item)
        elif start <= item["pushed_at"][:10] <= end: report["recently_updated"].append(item)
    return report


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--days", type=int, default=7); p.add_argument("--date", type=date.fromisoformat, default=date.today())
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.days < 1: p.error("--days must be positive")
    queries = daily_papers_config()["project_queries"]
    if not queries or not all(isinstance(q, str) and q.strip() for q in queries): p.error("daily_papers.project_queries must contain search queries")
    report = discover(queries, args.days, args.date)
    write_json_out(report, args.output)
    print(f"{len(report['new_projects'])} new; {len(report['recently_updated'])} recently updated; {report['status']}", file=sys.stderr)
    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
