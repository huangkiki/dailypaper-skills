#!/usr/bin/env python3
"""Paper Reading Daemon — Zotero batch reader with rate-limit/quota backoff."""
from __future__ import annotations

import argparse, json, logging, os, re, shutil, sqlite3, subprocess, sys, time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parent / "_shared"), str(_HERE / "assets")):
    if _p not in sys.path: sys.path.insert(0, _p)

from user_config import build_ac, concepts_dir, load_fastcore, obsidian_vault_path, paper_notes_dir, temp_file_path, zotero_db_path, zotero_storage_dir
from zotero_helper import collection_path_from_map, get_all_child_collections as _z_children, get_item_fields, load_collections_map, query_collection_items, query_pdf_attachment

ZOTERO_DB, ZOTERO_STORAGE = str(zotero_db_path()), str(zotero_storage_dir())
OBSIDIAN_VAULT, PAPER_NOTES_ROOT, CONCEPTS_ROOT = str(obsidian_vault_path()), str(paper_notes_dir()), str(concepts_dir())
_STATE_DIR = os.path.expanduser(os.environ.get("PAPER_DAEMON_STATE_DIR", "~/.claude"))
PROGRESS_FILE, LOG_FILE, PID_FILE = (os.path.join(_STATE_DIR, f) for f in ("paper_daemon_progress.json", "paper_daemon.log", "paper_daemon.pid"))
INITIAL_WAIT, MAX_WAIT, WAIT_MULTIPLIER, BETWEEN_PAPERS_WAIT, QUOTA_WAIT_TIME = 60, 21600, 2, 5, 1800

os.makedirs(_STATE_DIR, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", handlers=[logging.FileHandler(LOG_FILE), logging.StreamHandler()])
logger = logging.getLogger(__name__)

_SUB_TRANS = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-")
_GREEK = (("π", "pi"), ("ϕ", "phi"), ("φ", "phi"), ("α", "alpha"), ("β", "beta"), ("γ", "gamma"))
_NON_ALNUM_RE, _YEAR_PREFIX_RE = re.compile(r"[^a-z0-9]+"), re.compile(r"^(?:19|20)\d{2}_(.+)$")
_RESET_RE = re.compile(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*\(([^)]+)\))?", re.IGNORECASE)
_ARXIV_EXTRA_RE, _ARXIV_URL_RE = re.compile(r"arXiv[:\s]+(\d{4}\.\d{4,5})", re.IGNORECASE), re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})")
_NOTES_MATCH_CACHE: tuple | None = None
_LIB = load_fastcore()
_HALF_FN = _LIB.ac_has_half_substr if _LIB is not None else None


def acquire_lock() -> bool:
    if os.path.exists(PID_FILE):
        try: os.kill(int(Path(PID_FILE).read_text().strip()), 0); return False
        except (OSError, ValueError): pass
    Path(PID_FILE).write_text(str(os.getpid())); return True


def release_lock() -> None: Path(PID_FILE).unlink(missing_ok=True)
def wait_for_quota_reset(wait_seconds: int | None = None) -> None:
    sec = QUOTA_WAIT_TIME if wait_seconds is None else wait_seconds
    logger.info("⏳ 配额受限，等待 %d 分钟...", max(1, sec // 60)); time.sleep(sec)


def detect_limit_error(output: str) -> str | None:
    t = output.lower()
    if "rate limit" in t or "too many requests" in t: return "RATE_LIMIT"
    return "QUOTA_LIMIT" if any(k in t for k in ("hit your limit", "usage limit", "resets")) else None


def parse_reset_wait_seconds(message: str) -> int | None:
    if not (m := _RESET_RE.search(message)): return None
    hour, minute, ampm, tz_name = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower(), m.group(4) or "Asia/Shanghai"
    if ampm == "pm" and hour < 12: hour += 12
    elif ampm == "am" and hour == 12: hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59): return None
    try: now = datetime.now(ZoneInfo(tz_name))
    except Exception: return None
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now: target += timedelta(days=1)
    return max(60, int((target - now).total_seconds()))


def copy_zotero_db() -> str:
    tmp_db = str(temp_file_path("zotero_readonly.sqlite")); shutil.copy(ZOTERO_DB, tmp_db); return tmp_db


def get_collection_id_and_path(db_path: str, collection_name: str) -> tuple[int | None, str | None]:
    with closing(sqlite3.connect(db_path)) as conn: cols = load_collections_map(conn)
    target = collection_name.lower()
    for exact in (True, False):
        for cid, info in cols.items():
            nl = info["name"].lower()
            if (nl == target) if exact else (target in nl): return cid, collection_path_from_map(cols, cid)
    return None, None


def get_all_child_collections(db_path: str, collection_id: int) -> list[int]:
    with closing(sqlite3.connect(db_path)) as conn: return _z_children(conn, collection_id)


def get_papers_in_collection(db_path: str, collection_id: int) -> list[dict]:
    with closing(sqlite3.connect(db_path)) as conn:
        return [{"item_id": r[0], "title": r[1]} for r in query_collection_items(conn, _z_children(conn, collection_id))]


def get_pdf_path(db_path: str, item_id: int) -> str | None:
    with closing(sqlite3.connect(db_path)) as conn: p, _ = query_pdf_attachment(conn, item_id, ZOTERO_STORAGE)
    return str(p) if p else None


def get_paper_online_source(db_path: str, item_id: int) -> dict | None:
    with closing(sqlite3.connect(db_path)) as conn: fields = get_item_fields(conn, item_id)
    res: dict[str, str] = {}
    if m := _ARXIV_EXTRA_RE.search(fields.get("extra", "")): res["arxiv_id"] = m.group(1)
    if doi := fields.get("DOI", ""): res["doi"] = doi
    if url := fields.get("url", ""):
        res["url"] = url
        if "arxiv_id" not in res and (m := _ARXIV_URL_RE.search(url)): res["arxiv_id"] = m.group(1)
    return res or None


def _normalize_method_name(value: str) -> str:
    s = value.strip().lower()
    if not s.isascii():
        s = s.translate(_SUB_TRANS)
        for src, dst in _GREEK: s = s.replace(src, dst)
    if "&" in s: s = s.replace("&", "and")
    return s if s.isalnum() else _NON_ALNUM_RE.sub("", s)


def get_existing_notes() -> dict[str, str]:
    existing: dict[str, str] = {}
    if not os.path.isdir(PAPER_NOTES_ROOT): return existing
    stack = [PAPER_NOTES_ROOT]
    while stack:
        cur = stack.pop(); moc = f"{os.path.basename(cur)}.md"
        with os.scandir(cur) as it:
            for e in it:
                if e.name[0] == "_": continue
                if e.is_dir(): stack.append(e.path)
                elif e.name.endswith(".md") and e.name != moc and e.is_file():
                    stem = e.name[:-3]; cands = [stem] + ([m.group(1)] if (m := _YEAR_PREFIX_RE.match(stem)) else [])
                    for c in cands:
                        if mn := _normalize_method_name(c): existing[mn] = e.path
    return existing


def title_matches_note(title: str, existing_notes: dict[str, str]) -> bool:
    global _NOTES_MATCH_CACHE
    if not title or not existing_notes: return False
    c1, c2 = _normalize_method_name(title), (_normalize_method_name(title.split(":", 1)[0]) if ":" in title else "")
    if c1 in existing_notes or (c2 and c2 in existing_notes): return True
    key_id = (id(existing_notes), len(existing_notes))
    if _NOTES_MATCH_CACHE is None or _NOTES_MATCH_CACHE[0] != key_id:
        long_notes = tuple((k, len(k)) for k in existing_notes if len(k) > 3)
        ac = build_ac(_LIB, [k.encode("ascii") for k, _ in long_notes]) if (_LIB is not None and long_notes and all(k.isascii() for k, _ in long_notes)) else None
        _NOTES_MATCH_CACHE = (key_id, (long_notes, ac))
    long_notes, ac = _NOTES_MATCH_CACHE[1]
    for cand in ((c1, c2) if c2 and c2 != c1 else (c1,)):
        if not cand: continue
        if ac is not None and cand.isascii():
            b = cand.encode("ascii")
            if _HALF_FN(ac, b, len(b)): return True
        elif any(ln * 2 >= len(cand) and k in cand for k, ln in long_notes): return True
    return False


def load_progress() -> dict:
    return json.loads(Path(PROGRESS_FILE).read_text()) if os.path.exists(PROGRESS_FILE) else {"completed": [], "failed": [], "current": None, "started_at": None}


def save_progress(progress: dict) -> None:
    os.makedirs(os.path.dirname(PROGRESS_FILE), exist_ok=True); Path(PROGRESS_FILE).write_text(json.dumps(progress, indent=2, ensure_ascii=False))


def call_claude_code(paper_source: dict, collection_path: str, item_id: int) -> tuple[bool, str]:
    aid = paper_source.get("arxiv_id", "")
    lines = [*(f"{k}: {paper_source[f]}" for k, f in (("PDF 路径", "pdf_path"), ("DOI", "doi"), ("URL", "url"), ("论文标题", "title")) if paper_source.get(f)),
             *([f"arXiv ID: {aid}", f"arXiv HTML: https://arxiv.org/html/{aid}", f"arXiv PDF: https://arxiv.org/pdf/{aid}.pdf"] if aid else []),
             f"Zotero 分类路径: {collection_path}", f"Zotero ItemID: {item_id}"]
    prompt = ("请严格按照 paper-reader SKILL.md 完整精读这篇论文并保存结构化中文笔记（标题后第一节放基于证据的独立锐评，含元信息、公式、图表、表格、概念库补充与 Zotero 分类同步）。\n\n"
              + "\n".join(lines) + f"\n\n笔记根目录: {PAPER_NOTES_ROOT}\n概念库位置: {CONCEPTS_ROOT}\n直接开始处理，无需确认。")
    try:
        res = subprocess.run(["claude", "-p", prompt, "--model", "opus", "--permission-mode", "acceptEdits", "--dangerously-skip-permissions"], capture_output=True, text=True, timeout=900)
        out = res.stdout + res.stderr; lim = detect_limit_error(out)
        if lim == "RATE_LIMIT": return False, "RATE_LIMIT"
        if lim == "QUOTA_LIMIT": return False, f"QUOTA_LIMIT|{out[:200]}"
        return (True, "") if res.returncode == 0 else (False, out[:500])
    except subprocess.TimeoutExpired: return False, "TIMEOUT"
    except Exception as e: return False, str(e)


def process_collection(collection_name: str, resume: bool = True) -> None:
    db_path = copy_zotero_db(); cid, cpath = get_collection_id_and_path(db_path, collection_name)
    if not cid: logger.error("找不到分类: %s", collection_name); return
    progress = load_progress() if resume else {"completed": [], "failed": [], "current": None, "started_at": None}
    progress["started_at"] = progress["started_at"] or datetime.now().isoformat()
    done_set, existing, pending, skipped = set(progress["completed"]), get_existing_notes(), [], 0
    for p in get_papers_in_collection(db_path, cid):
        iid, title = p["item_id"], p["title"]
        if iid in done_set: continue
        if title_matches_note(title, existing): skipped += 1; progress["completed"].append(iid); done_set.add(iid); continue
        pdf, src = get_pdf_path(db_path, iid), {"title": title}
        if pdf and os.path.exists(pdf): src["pdf_path"] = pdf
        elif online := get_paper_online_source(db_path, iid): src.update(online)
        else: continue
        pending.append({**p, "source": src})
    if skipped: save_progress(progress)
    wait_time, i = INITIAL_WAIT, 0
    while i < len(pending):
        p = pending[i]; progress["current"] = {"item_id": p["item_id"], "title": p["title"]}; save_progress(progress)
        ok, err = call_claude_code(p["source"], cpath or "", p["item_id"])
        if ok:
            progress["completed"].append(p["item_id"]); progress["current"] = None; save_progress(progress); wait_time = INITIAL_WAIT
            if i < len(pending) - 1: time.sleep(BETWEEN_PAPERS_WAIT)
        elif err == "RATE_LIMIT": time.sleep(wait_time); wait_time = min(wait_time * WAIT_MULTIPLIER, MAX_WAIT); pending.insert(i + 1, p)
        elif err.startswith("QUOTA_LIMIT"): wait_for_quota_reset(parse_reset_wait_seconds(err)); pending.insert(i + 1, p)
        else: progress["failed"].append({"item_id": p["item_id"], "title": p["title"], "error": err[:200]}); save_progress(progress)
        i += 1
    progress.update(current=None, finished_at=datetime.now().isoformat()); save_progress(progress)


def main() -> None:
    p = argparse.ArgumentParser(description="Paper Reading Daemon")
    p.add_argument("--collection", "-c"); p.add_argument("--status", "-s", action="store_true")
    p.add_argument("--no-resume", action="store_true"); p.add_argument("--list", "-l", action="store_true")
    args = p.parse_args()
    if args.status:
        pr = load_progress()
        print(f"\n=== Paper Daemon 状态 ===\n开始时间: {pr.get('started_at', 'N/A')}\n完成时间: {pr.get('finished_at', '进行中...')}\n已完成: {len(pr.get('completed', []))} 篇\n失败: {len(pr.get('failed', []))} 篇"); return
    if args.list:
        with sqlite3.connect(copy_zotero_db()) as conn:
            for name, cnt in conn.execute("SELECT c.collectionName, COUNT(ci.itemID) FROM collections c LEFT JOIN collectionItems ci ON c.collectionID=ci.collectionID GROUP BY c.collectionID HAVING COUNT(ci.itemID)>0 ORDER BY c.collectionName"):
                print(f"  {name}: {cnt} 篇")
        return
    if not args.collection: return p.print_help()
    if not acquire_lock(): logger.error("另一个 paper_daemon 进程正在运行！"); return
    try: process_collection(args.collection, resume=not args.no_resume)
    finally: release_lock()


if __name__ == "__main__":
    main()
