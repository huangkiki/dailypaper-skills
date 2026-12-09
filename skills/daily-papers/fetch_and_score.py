#!/usr/bin/env python3
"""Fetch, score (C Aho-Corasick accelerated + exact Python fallback), deduplicate, and rank papers."""
from __future__ import annotations

import argparse, json, os, re, sys, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

_DIR = Path(__file__).resolve().parent
for _p in (str(_DIR.parent / "_shared"), str(_DIR)):
    if _p not in sys.path: sys.path.insert(0, _p)

from agent_ranker import prepare_request
from jev_ranker import RankingError, rank_papers
from parse_arxiv import parse as parse_arxiv_xml
from user_config import build_ac, daily_papers_config, daily_papers_dir, extract_arxiv_id, load_fastcore, temp_file_path, write_json_out

_CONFIG = daily_papers_config()
KEYWORDS, NEGATIVE_KEYWORDS, DOMAIN_BOOST_KEYWORDS = _CONFIG["keywords"], _CONFIG["negative_keywords"], _CONFIG["domain_boost_keywords"]
ARXIV_CATEGORIES, MIN_SCORE, TOP_N = _CONFIG["arxiv_categories"], _CONFIG["min_score"], _CONFIG["top_n"]
DAILYPAPERS_DIR = daily_papers_dir()
HISTORY_PATH = DAILYPAPERS_DIR / ".history.json"

_ABS_ID_RE, _WORD_RE = re.compile(r"arxiv\.org/abs/(\d{4}\.\d{4,5})"), re.compile(r"\w+")
_KW_RE_CACHE: dict[str, re.Pattern[str]] = {}
_SC_SIG: tuple = ()
_SC_AC = _SC_FN = None
_SC_PY: tuple = ()


def _invalidate_scorer_cache() -> None:
    global _SC_SIG
    _SC_SIG = ()


def keyword_matches(keyword: str, text: str) -> bool:
    kw = keyword.casefold()
    if kw.isascii() and kw.isalnum():
        if (pat := _KW_RE_CACHE.get(kw)) is None: pat = _KW_RE_CACHE[kw] = re.compile(r"\b" + re.escape(kw) + r"\b")
        return pat.search(text) is not None
    return kw in text


def _compile_scorer() -> None:
    global _SC_SIG, _SC_AC, _SC_FN, _SC_PY
    def split(kws):
        ws, ps = [], []
        for raw in kws:
            k = raw.casefold()
            (ws if (k.isascii() and k.isalnum()) else ps).append(k)
        return frozenset(ws), tuple(ws), tuple(ps)

    nw, _, np_ = split(NEGATIVE_KEYWORDS)
    pw, pwl, pp = split(KEYWORDS)
    dw, dwl, dp = split(DOMAIN_BOOST_KEYWORDS)
    _SC_PY = (nw, np_, pw, pwl, pp, dw, dwl, dp)
    lib, _SC_AC, _SC_FN = load_fastcore(), None, None
    if lib is not None and all(k.isascii() for k in (*KEYWORDS, *NEGATIVE_KEYWORDS, *DOMAIN_BOOST_KEYWORDS)):
        pats, kinds, wbs = [], [], []
        for kind, lst in ((0, NEGATIVE_KEYWORDS), (1, KEYWORDS), (2, DOMAIN_BOOST_KEYWORDS)):
            for k in lst: pats.append(k.lower().encode("ascii")); kinds.append(kind); wbs.append(1 if k.isalnum() else 0)
        _SC_AC = build_ac(lib, pats, kinds, wbs)
        _SC_FN = lib.ac_score_paper if _SC_AC else None
    _SC_SIG = (id(KEYWORDS), len(KEYWORDS), id(NEGATIVE_KEYWORDS), len(NEGATIVE_KEYWORDS), id(DOMAIN_BOOST_KEYWORDS), len(DOMAIN_BOOST_KEYWORDS))


def score_paper(paper: dict, is_trending: bool = False) -> int:
    if _SC_SIG != (id(KEYWORDS), len(KEYWORDS), id(NEGATIVE_KEYWORDS), len(NEGATIVE_KEYWORDS), id(DOMAIN_BOOST_KEYWORDS), len(DOMAIN_BOOST_KEYWORDS)):
        _compile_scorer()
    title, abstract = paper["title"], paper["abstract"]
    if _SC_FN is not None and title.isascii() and abstract.isascii():
        tb, ab = title.encode("ascii"), abstract.encode("ascii")
        return _SC_FN(_SC_AC, tb, len(tb), ab, len(ab), 1 if is_trending else 0, int(paper.get("hf_upvotes", 0) or 0) if is_trending else 0)

    nw, np_, pw, pwl, pp, dw, dwl, dp = _SC_PY
    tcf, acf = title.casefold(), abstract.casefold()
    text_cf = f"{tcf} {acf}"
    if any(p in text_cf for p in np_): return -999
    tw = set(_WORD_RE.findall(tcf))
    all_w = tw | set(_WORD_RE.findall(acf))
    if nw and not nw.isdisjoint(all_w): return -999

    score = kh = 0
    if len(pwl) == len(pw):
        th, ah = len(pw & tw), len((pw & all_w) - tw)
        score += 3 * th + ah; kh += th + ah
    else:
        for w in pwl:
            if w in tw: score += 3; kh += 1
            elif w in all_w: score += 1; kh += 1
    for p in pp:
        if p in tcf: score += 3; kh += 1
        elif p in text_cf: score += 1; kh += 1
    dh = (len(dw & all_w) if len(dwl) == len(dw) else sum(1 for w in dwl if w in all_w)) + sum(1 for p in dp if p in text_cf)
    score += 2 if dh >= 2 else dh
    if is_trending:
        up = paper.get("hf_upvotes", 0) or 0
        if kh or dh: score += 3 if up >= 10 else (2 if up >= 5 else (1 if up >= 2 else 0))
        elif up >= 20: score += 1
    return score


def fetch_url(url: str, timeout: int = 30) -> str:
    try:
        with urlopen(Request(url, headers={"User-Agent": "daily-papers-bot/1.0"}), timeout=timeout) as r: return r.read().decode("utf-8")
    except Exception as e:
        print(f"  [WARN] fetch failed {url}: {e}", file=sys.stderr); return ""


def fetch_hf_papers(start_date=None, end_date=None) -> list[dict]:
    jobs = [(f"https://huggingface.co/api/daily_papers?date={(start_date + timedelta(days=i)).isoformat()}&limit=100", "hf-daily")
            for i in range((end_date - start_date).days + 1)] if (start_date and end_date) else [("https://huggingface.co/api/daily_papers?limit=50", "hf-daily")]
    jobs.append(("https://huggingface.co/api/daily_papers?sort=trending&limit=50", "hf-trending"))

    def run_job(job):
        ep, src = job
        try: items = json.loads(fetch_url(ep) or "[]")
        except json.JSONDecodeError: return []
        out = []
        for item in items:
            p = item.get("paper", {}); aid = p.get("id", "")
            if not aid: continue
            ra = p.get("authors", [])
            auth = ", ".join(n for a in ra if (n := (a.get("name", "") if isinstance(a, dict) else a if isinstance(a, str) else ""))) if isinstance(ra, list) else str(ra)
            paper = {"title": p.get("title", ""), "authors": auth, "affiliations": "", "abstract": p.get("summary", ""),
                     "url": f"https://arxiv.org/abs/{aid}", "pdf": f"https://arxiv.org/pdf/{aid}", "date": (p.get("publishedAt") or "")[:10],
                     "score": 0, "category": "", "source": src, "hf_upvotes": p.get("upvotes", 0)}
            paper["score"] = score_paper(paper, is_trending=(src == "hf-trending"))
            if paper["score"] >= 0: out.append((aid, paper))
        return out

    papers: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
        for batch in pool.map(run_job, jobs):
            for aid, p in batch:
                if aid not in papers or p["score"] > papers[aid]["score"]: papers[aid] = p
    return list(papers.values())


def fetch_arxiv_papers(start_date=None, end_date=None, days: int = 1) -> list[dict]:
    cats = "+OR+".join(f"cat:{c}" for c in ARXIV_CATEGORIES)
    xml_text = fetch_url(f"https://export.arxiv.org/api/query?search_query=({cats})&sortBy=submittedDate&sortOrder=descending&max_results={min(400 * days, 3000)}", timeout=max(60, 30 * days))
    if not xml_text: return []
    try: parsed = parse_arxiv_xml(xml_text)
    except ET.ParseError: return []
    s0, s1 = (start_date.isoformat(), end_date.isoformat()) if (days > 1 and start_date and end_date) else ("", "")
    out = []
    for p in parsed:
        if s0 and len(p["date"]) == 10 and (p["date"] < s0 or p["date"] > s1): continue
        p["score"] = score_paper(p)
        if p["score"] >= 0: out.append(p)
    return out


def load_history() -> list[dict]:
    try: return json.loads(HISTORY_PATH.read_text(encoding="utf-8")) if HISTORY_PATH.exists() else []
    except (json.JSONDecodeError, OSError): return []


def load_fallback_ids(days: int = 7) -> set[str]:
    ids, today = set(), datetime.now().date()
    for d in range(1, days + 1):
        day = (today - timedelta(days=d)).isoformat()
        for suf in ("论文推荐", "paper-recommendations"):
            if (fp := DAILYPAPERS_DIR / f"{day}-{suf}.md").is_file(): ids.update(_ABS_ID_RE.findall(fp.read_text(encoding="utf-8")))
    return ids


def merge_and_dedup(hf_papers: list[dict], arxiv_papers: list[dict], target_date, days: int = 1, top_n: int = TOP_N) -> list[dict]:
    by_id: dict[str, dict] = {}
    for p in (*hf_papers, *arxiv_papers):
        aid = extract_arxiv_id(p["url"])
        if aid and (aid not in by_id or p["score"] > by_id[aid]["score"]): by_id[aid] = p
    if days > 1:
        return sorted((p for p in by_id.values() if p["score"] >= MIN_SCORE), key=lambda x: x["score"], reverse=True)[:top_n]
    history = load_history(); hids: dict[str, str] = {}
    for h in history:
        hid, hd = h.get("id", ""), h.get("date", "")
        if hid and hd and (hid not in hids or hd < hids[hid]): hids[hid] = hd
    if len(history) < 10:
        for fid in load_fallback_ids(): hids.setdefault(fid, "unknown")
    deduped, removed, is_weekend = {}, 0, target_date.weekday() >= 5
    for aid, p in by_id.items():
        if aid in hids:
            if is_weekend and p.get("source") == "hf-trending" and (p.get("hf_upvotes") or 0) >= 5:
                deduped[aid] = {**p, "is_re_recommend": True, "last_recommend_date": hids[aid]}
            else: removed += 1
        else: deduped[aid] = p
    cands = sorted((p for p in deduped.values() if p["score"] >= MIN_SCORE), key=lambda x: x["score"], reverse=True)
    if len(cands) < (bf := min(20, top_n)) and removed > 0:
        cands.extend(sorted(({**p, "is_re_recommend": True, "last_recommend_date": hids.get(aid, "unknown")}
                             for aid, p in by_id.items() if aid not in deduped and p["score"] >= MIN_SCORE),
                            key=lambda x: x["score"], reverse=True)[:bf - len(cands)])
    return cands[:top_n]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--date"); p.add_argument("--days", type=int, default=1); p.add_argument("--output", type=Path)
    p.add_argument("--ranker", choices=("agent", "jev", "keyword")); p.add_argument("--candidates-output", type=Path); p.add_argument("--usage-output", type=Path)
    args = p.parse_args()
    tdate = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now().date()
    days, top_n = max(1, args.days), TOP_N * max(1, args.days)
    sdate, backend, pool_size = tdate - timedelta(days=days - 1), args.ranker or _CONFIG["ranking"]["backend"], _CONFIG["candidate_pool_size"]
    if type(TOP_N) is not int or TOP_N < 1: p.error("daily_papers.top_n must be a positive integer")
    if backend not in ("agent", "jev", "keyword"): p.error("daily_papers.ranking.backend must be agent, jev or keyword")
    if type(pool_size) is not int or pool_size < TOP_N: p.error("candidate_pool_size must be >= top_n")
    if backend == "jev" and not os.environ.get("TYPESAFE_API_KEY", "").strip():
        p.error("Set TYPESAFE_API_KEY for Jev, or use --ranker agent (no extra key) / --ranker keyword")
    usage_path = args.usage_output or temp_file_path("daily_papers_ranking.json")
    outs = [x.resolve() for x in (args.output, args.candidates_output, usage_path) if x is not None]
    if len(set(outs)) != len(outs): p.error("Output, raw candidates, and ranking report must be different files")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(fetch_hf_papers, sdate, tdate), pool.submit(fetch_arxiv_papers, sdate, tdate, days)
        cands = merge_and_dedup(f1.result(), f2.result(), tdate, days=days, top_n=pool_size * days)
    if args.candidates_output: write_json_out(cands, args.candidates_output)
    if backend == "agent":
        try: result = prepare_request(cands, _CONFIG, top_n)
        except ValueError as err: p.error(str(err))
        result.update(date=tdate.isoformat(), days=days)
        report = {"backend": "agent", "status": "awaiting_agent", "run_id": result["run_id"], "candidate_count": len(cands), "selected_count": None, "requested_top_n": top_n, "usage": None, "usage_complete": False}
    elif backend == "jev":
        try: result, report = rank_papers(cands, _CONFIG, top_n)
        except RankingError as err: write_json_out(err.report, usage_path); p.exit(1, f"Jev ranking failed: {err}. Partial report: {usage_path}\n")
    else:
        result = cands[:top_n]
        report = {"backend": "keyword", "status": "complete", "candidate_count": len(cands), "selected_count": len(result), "usage": {"input_tokens": 0, "output_tokens": 0}}
    report.update(date=tdate.isoformat(), days=days)
    write_json_out(report, usage_path); write_json_out(result, args.output)


if __name__ == "__main__":
    main()
