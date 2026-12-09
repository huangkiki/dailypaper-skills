#!/usr/bin/env python3
"""Fetch GitHub Trending repositories, score against research keywords, output JSON."""
from __future__ import annotations

import argparse, html as ihtml, re, ssl, sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "_shared"))
try: from user_config import daily_papers_config, write_json_out
except Exception: daily_papers_config = write_json_out = None

_TAG_RE, _ROW_SPLIT_RE = re.compile(r"<[^>]+>"), re.compile(r'<article class="Box-row">')
_REPO_RE = re.compile(r'<h2[^>]*>\s*<a\b[^>]*\shref="/([^"]+)"')
_DESC_RE = re.compile(r'<p class="col-9[^"]*"[^>]*>\s*(.*?)\s*</p>', re.S)
_LANG_RE = re.compile(r'itemprop="programmingLanguage">\s*([^<]+?)\s*</span>')
_TOTALS_RE = re.compile(r"Link--muted[^>]*>\s*<svg[\s\S]*?</svg>\s*([\d,]+)")
_PERIOD_RE = {k: re.compile(rf"([\d,]+)\s+stars\s+{re.escape(w)}") for k, w in (("daily", "today"), ("weekly", "this week"), ("monthly", "this month"))}


def log(msg: str) -> None: print(msg, file=sys.stderr, flush=True)
def strip_tags(fragment: str) -> str: return ihtml.unescape(_TAG_RE.sub("", fragment)).strip()


def fetch_html(url: str, timeout: int = 30) -> str:
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 github-trending-bot/1.0"})
    try:
        with urlopen(req, timeout=timeout) as r: return r.read().decode("utf-8", errors="replace")
    except (ssl.SSLError, URLError) as exc:
        if not isinstance(exc, ssl.SSLError) and not isinstance(getattr(exc, "reason", exc), ssl.SSLError): raise
        ctx = ssl.create_default_context(); ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with urlopen(req, timeout=timeout, context=ctx) as r: return r.read().decode("utf-8", errors="replace")


def parse_trending(html_text: str, period: str) -> list[dict]:
    period_re, repos = _PERIOD_RE[period], []
    to_int = lambda s: int(s.replace(",", "")) if s else 0
    for blk in _ROW_SPLIT_RE.split(html_text)[1:]:
        if not (m := _REPO_RE.search(blk)): continue
        full = m.group(1).strip().strip("/")
        if full.count("/") != 1: continue
        owner, name = full.split("/", 1)
        dm, lm, wm, totals = _DESC_RE.search(blk), _LANG_RE.search(blk), period_re.search(blk), _TOTALS_RE.findall(blk)
        repos.append({
            "repo": full, "owner": owner, "name": name, "url": f"https://github.com/{full}",
            "description": strip_tags(dm.group(1)) if dm else "", "language": lm.group(1).strip() if lm else "",
            "stars_total": to_int(totals[0]) if totals else 0, "forks_total": to_int(totals[1]) if len(totals) > 1 else 0,
            "stars_period": to_int(wm.group(1)) if wm else 0, "period": period,
        })
    return repos


def load_keywords() -> tuple[list[str], list[str], list[str]]:
    if daily_papers_config is None: return [], [], []
    cfg = daily_papers_config()
    return ([k.lower() for k in cfg.get("keywords", [])], [k.lower() for k in cfg.get("negative_keywords", [])], [k.lower() for k in cfg.get("domain_boost_keywords", [])])


def score_repo(repo: dict, keywords, negatives, boosts) -> None:
    text = f"{repo['repo']} {repo['description']} {repo['language']}".lower()
    matched, boosted, negatived = [k for k in keywords if k in text], [k for k in boosts if k in text], [k for k in negatives if k in text]
    score = 2 * len(matched) + len(boosted) - 3 * len(negatived)
    repo.update(score=score, matched_keywords=sorted(set(matched + boosted)), relevant=bool(matched or boosted) and score >= 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="weekly", choices=["daily", "weekly", "monthly"])
    ap.add_argument("--language", default=""); ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    repos = parse_trending(fetch_html(f"https://github.com/trending?since={args.since}" + (f"&l={args.language}" if args.language else "")), args.since)
    kws, negs, boosts = load_keywords()
    for r in repos: score_repo(r, kws, negs, boosts)
    repos.sort(key=lambda r: r["stars_period"], reverse=True)
    for i, r in enumerate(repos, 1): r["rank"] = i
    write_json_out(repos, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
