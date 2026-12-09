#!/usr/bin/env python3
"""Update the DailyPapers .history.json with O(N+M) deduplication and 30-day retention."""
from __future__ import annotations

import argparse, json, re, sys
from datetime import datetime, timedelta
from pathlib import Path

_SHARED_DIR = Path(__file__).resolve().parent.parent / "_shared"
if str(_SHARED_DIR) not in sys.path: sys.path.insert(0, str(_SHARED_DIR))
from user_config import daily_papers_dir, temp_file_path

HISTORY_FILE = daily_papers_dir() / ".history.json"
DAYS_TO_KEEP = 30
_ABS_RE, _SEC_RE = re.compile(r"arxiv\.org/abs/(\d+\.\d+)"), re.compile(r"^### \d+\. (.+)$", re.MULTILINE)


def load_history() -> list:
    try: return json.loads(HISTORY_FILE.read_text(encoding="utf-8")) if HISTORY_FILE.exists() else []
    except (json.JSONDecodeError, OSError): return []


def save_history(history: list) -> None:
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def extract_arxiv_id_from_url(url: str) -> str:
    m = _ABS_RE.search(url)
    return m.group(1) if m else ""


def load_from_enriched(path: str) -> list[dict]:
    return [{"id": aid, "title": p.get("title", "")[:200], "score": p.get("score", 0)}
            for p in json.loads(Path(path).read_text(encoding="utf-8"))
            if (aid := p.get("arxiv_id") or extract_arxiv_id_from_url(p.get("url", "")))]


def load_from_recommendation(path: str) -> list[dict]:
    content = Path(path).read_text(encoding="utf-8")
    sections = list(_SEC_RE.finditer(content))
    if not sections: return [{"id": aid, "title": ""} for aid in _ABS_RE.findall(content)]
    return [{"id": am.group(1), "title": m.group(1).strip()[:200]}
            for i, m in enumerate(sections)
            if (am := _ABS_RE.search(content, m.start(), sections[i + 1].start() if i + 1 < len(sections) else len(content)))]


def update_history(entries: list, date: str, preserve_earliest: bool = True) -> int:
    by_id: dict[str, dict] = {}
    for h in load_history():
        aid, hdate = h.get("id", ""), h.get("date", "")
        if not aid: continue
        prev = by_id.get(aid)
        if prev is None or (hdate and (not prev["date"] or hdate < prev["date"])):
            by_id[aid] = {"id": aid, "date": hdate, "title": h.get("title", "")}
    added = 0
    for e in entries:
        aid = e.get("id", "")
        if not aid: continue
        prev = by_id.get(aid)
        if prev is None:
            by_id[aid] = {"id": aid, "date": date, "title": e.get("title", "")}; added += 1
        elif preserve_earliest and (not prev["date"] or prev["date"] > date):
            prev["date"] = date
    cutoff = (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=DAYS_TO_KEEP)).strftime("%Y-%m-%d")
    save_history([h for h in by_id.values() if h["date"] >= cutoff])
    return added


def main() -> None:
    p = argparse.ArgumentParser(description="Update recommendation history")
    p.add_argument("--arxiv-ids", nargs="+"); p.add_argument("--from-enriched"); p.add_argument("--from-recommendation")
    p.add_argument("--date", required=True)
    args = p.parse_args()
    if args.arxiv_ids: entries = [{"id": aid, "title": ""} for aid in args.arxiv_ids]
    elif args.from_enriched: entries = load_from_enriched(args.from_enriched)
    elif args.from_recommendation: entries = load_from_recommendation(args.from_recommendation)
    elif (auto := temp_file_path("daily_papers_enriched.json")).exists(): entries = load_from_enriched(str(auto))
    else: print("Error: Must specify --arxiv-ids, --from-enriched, or --from-recommendation", file=sys.stderr); sys.exit(1)
    print(f"Added {update_history(entries, args.date)} new entries to history")


if __name__ == "__main__":
    main()
