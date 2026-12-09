#!/usr/bin/env python3
"""ObsidianNotes Web Viewer — FastAPI backend (cached vault & concatenated search index)."""
from __future__ import annotations

import asyncio, bisect, json, os, pathlib, re, sys, time
from contextlib import asynccontextmanager
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

_SHARED_DIR = pathlib.Path(__file__).resolve().parent.parent / "skills" / "_shared"
if str(_SHARED_DIR) not in sys.path: sys.path.insert(0, str(_SHARED_DIR))
from user_config import load_user_config, parse_frontmatter, shared_config_path


def load_config() -> dict:
    fallback: dict = {}
    for cfg_dir in (pathlib.Path.home() / ".claude/skills/_shared", _SHARED_DIR):
        if not any((cfg_dir / n).is_file() for n in ("user-config.json", "user-config.local.json")): continue
        try: cfg = load_user_config(cfg_dir)
        except (OSError, ValueError):
            if os.environ.get("DAILYPAPER_CONFIG") or shared_config_path().exists(): raise
            continue
        fallback = fallback or cfg
        if (vault := os.path.expanduser(cfg.get("paths", {}).get("obsidian_vault", ""))) and os.path.isdir(vault): return cfg
    return fallback


CONFIG = load_config()
_PATHS = CONFIG.get("paths", {})
_v = os.path.expanduser(_PATHS.get("obsidian_vault", ""))
VAULT_PATH = _v if (_v and os.path.isdir(_v)) else str(pathlib.Path(__file__).resolve().parent.parent)
DAILY_DIR = os.path.join(VAULT_PATH, _PATHS.get("daily_papers_folder", "DailyPapers"))
TRENDING_DIR = os.path.join(VAULT_PATH, _PATHS.get("github_trending_folder", "GitHubTrending"))
_NOTES_ROOT = os.path.join(VAULT_PATH, _PATHS.get("paper_notes_folder", "论文笔记"))
NOTES_DIR = os.path.join(_NOTES_ROOT, "_待整理")
CONCEPTS_DIR = os.path.join(_NOTES_ROOT, _PATHS.get("concepts_folder", "_概念"))
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
WIKILINK_INDEX: dict[str, dict] = {}

_TIER_RE = re.compile(r"^\|\s*(🔥\s*必读|👀\s*值得看|💤\s*可跳过|⚠️\s*关注)\s*\|(.*)\|", re.MULTILINE)
_TIER_NAME_RE, _WL_RE, _DESC_RE = re.compile(r"^[🔥👀💤⚠️]\s*"), re.compile(r"\[\[([^\]]+)\]\]"), re.compile(r"[（(](.+?)[）)]")
_DATE_RE, _CAT_RE = re.compile(r"(\d{4}-\d{2}-\d{2})"), re.compile(r"^\d+-")
_TOOL_KEYS = {"WebFetch": ("url", 80), "Read": ("file_path", -1), "Bash": ("command", 60), "WebSearch": ("query", 60), "Skill": ("skill", 0), "Write": ("file_path", -1)}
_DIR_LIST_CACHE: dict[tuple[str, str], tuple[tuple[str, ...], tuple[int, ...]]] = {}
_NOTES_CACHE: tuple | None = None
_SEARCH_CACHE: tuple | None = None


def _safe_md_path(base_dir: str, *parts: str) -> str | None:
    if not base_dir or not os.path.isdir(base_dir): return None
    base_real, target = os.path.realpath(base_dir), os.path.realpath(os.path.join(base_dir, *parts) + ".md")
    try:
        if os.path.commonpath((base_real, target)) != base_real: return None
    except ValueError: return None
    return target if os.path.isfile(target) else None


def _dir_sig(root: str, skip_real: str = "") -> tuple[int, ...]:
    if not os.path.isdir(root): return ()
    ckey = (root, skip_real)
    if (cached := _DIR_LIST_CACHE.get(ckey)) is not None:
        try:
            if tuple(os.stat(d).st_mtime_ns for d in cached[0]) == cached[1]: return cached[1]
        except OSError: pass
    dirs_l, mtimes_l, stack = [], [], [root]
    while stack:
        cur = stack.pop()
        try: mtimes_l.append(os.stat(cur).st_mtime_ns); dirs_l.append(cur)
        except OSError: continue
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if not e.name.startswith(".") and e.is_dir(follow_symlinks=False) and not (skip_real and os.path.realpath(e.path) == skip_real):
                        stack.append(e.path)
        except OSError: pass
    _DIR_LIST_CACHE[ckey] = (tuple(dirs_l), (res := tuple(mtimes_l)))
    return res


def _get_notes_bundle():
    global _NOTES_CACHE
    if not os.path.isdir(_NOTES_ROOT): return [], {}, {}, None
    concepts_real = os.path.realpath(CONCEPTS_DIR)
    key = (_NOTES_ROOT, concepts_real, _dir_sig(_NOTES_ROOT, concepts_real))
    if _NOTES_CACHE is not None and _NOTES_CACHE[0] == key: return _NOTES_CACHE[1]
    notes_root, notes, stack = os.path.realpath(_NOTES_ROOT), [], [_NOTES_ROOT]
    while stack:
        cur = stack.pop(); parent_name = os.path.basename(cur); subdirs, md_files = [], []
        try:
            with os.scandir(cur) as it:
                for e in it:
                    name = e.name
                    if name[0] == ".": continue
                    if e.is_dir():
                        if os.path.realpath(e.path) != concepts_real: subdirs.append(e.path)
                    elif name.endswith(".md") and name[0] != "_" and e.is_file() and name[:-3] != parent_name:
                        md_files.append((name, name[:-3], e.path))
        except OSError: continue
        subdirs.sort(reverse=True); stack.extend(subdirs); md_files.sort()
        for _, stem, path in md_files:
            try:
                if os.path.commonpath((notes_root, os.path.realpath(path))) != notes_root: continue
            except ValueError: continue
            rel = os.path.relpath(path, _NOTES_ROOT).replace("\\", "/")
            notes.append({"id": rel[:-3], "filename": stem, "category": rel.rsplit("/", 1)[0] if "/" in rel else "", "path": path})
    by_id, counts = {n["id"]: n for n in notes}, {}
    for n in notes: k = n["filename"].casefold(); counts[k] = counts.get(k, 0) + 1
    unique_stem = {n["filename"].casefold(): n for n in notes if counts[n["filename"].casefold()] == 1}
    bundle = [notes, by_id, unique_stem, None]
    _NOTES_CACHE = (key, bundle)
    return bundle


def discover_paper_notes() -> list[dict]: return _get_notes_bundle()[0]
def _find_paper_note(note_id: str) -> dict | None:
    _, by_id, unique_stem, _ = _get_notes_bundle()
    return by_id[note_id] if note_id in by_id else (unique_stem.get(note_id.casefold()) if ("/" not in note_id and "\\" not in note_id) else None)
def _note_exists(name: str) -> bool: return _find_paper_note(name.removesuffix(".md")) is not None


def parse_tier_table(content: str) -> list[dict]:
    _, by_id, unique_stem, _ = _get_notes_bundle()
    tiers = []
    for m in _TIER_RE.finditer(content):
        label, papers = m.group(1).strip(), []
        for seg in m.group(2).split("·"):
            if not (wl := _WL_RE.search(seg)): continue
            pname = wl.group(1); key = pname.removesuffix(".md"); dm = _DESC_RE.search(seg)
            papers.append({"name": pname, "description": dm.group(1) if dm else "",
                           "has_note": (key in by_id) or ("/" not in key and "\\" not in key and key.casefold() in unique_stem)})
        tiers.append({"tier": _TIER_NAME_RE.sub("", label), "emoji": label[0], "papers": papers})
    return tiers


def build_wikilink_index() -> None:
    global WIKILINK_INDEX
    idx: dict[str, dict] = {}
    notes, _, unique_stem, _ = _get_notes_bundle()
    for n in notes:
        entry = {"type": "note", "path": n["id"]}; idx[n["id"]] = entry
        if n["filename"].casefold() in unique_stem: idx[n["filename"]] = entry
    if os.path.isdir(CONCEPTS_DIR):
        for r, _, fs in os.walk(CONCEPTS_DIR):
            for f in fs:
                if f.endswith(".md"): idx[f[:-3]] = {"type": "concept", "path": os.path.relpath(os.path.join(r, f), VAULT_PATH).replace("\\", "/")[:-3]}
    if os.path.isdir(DAILY_DIR):
        for f in os.listdir(DAILY_DIR):
            if f.endswith(".md"): idx[f[:-3]] = {"type": "daily", "path": f"DailyPapers/{f[:-3]}"}
    WIKILINK_INDEX = idx


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    build_wikilink_index(); yield

app = FastAPI(title="ObsidianNotes Viewer", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _read_note_resp(fpath: str | None) -> dict:
    if not fpath: return {"error": "not found"}
    meta, body = parse_frontmatter(pathlib.Path(fpath).read_text(encoding="utf-8"))
    return {"frontmatter": meta, "content": body}


def _list_md_dir(folder: str, mapper) -> list[dict]:
    if not os.path.isdir(folder): return []
    out = []
    for f in sorted(os.listdir(folder), reverse=True):
        if f.endswith(".md"):
            with open(os.path.join(folder, f), encoding="utf-8") as fh: meta, _ = parse_frontmatter(fh.read(2000))
            out.append(mapper(f, meta))
    return out


@app.get("/")
def index(): return FileResponse(os.path.join(STATIC_DIR, "index.html"))

@app.get("/api/daily-papers")
def list_daily_papers():
    return _list_md_dir(DAILY_DIR, lambda f, m: {"filename": f[:-3], "date": dm.group(1) if (dm := _DATE_RE.match(f)) else m.get("date", ""),
                                                 "is_weekly": "一周" in f or "weekly" in f.lower(), "range": m.get("range", ""), "tags": m.get("tags", [])})

@app.get("/api/daily-papers/{filename}")
def get_daily_paper(filename: str):
    if not (fpath := _safe_md_path(DAILY_DIR, filename)): return {"error": "not found"}
    content = pathlib.Path(fpath).read_text(encoding="utf-8"); meta, body = parse_frontmatter(content)
    return {"frontmatter": meta, "content": body, "tiers": parse_tier_table(content)}

@app.get("/api/github-trending")
def list_github_trending():
    return _list_md_dir(TRENDING_DIR, lambda f, m: {"filename": f[:-3], "date": m.get("date", dm.group(1) if (dm := _DATE_RE.search(f)) else ""),
                                                    "period": m.get("period", ""), "tags": m.get("tags", [])})

@app.get("/api/github-trending/{filename}")
def get_github_trending(filename: str): return _read_note_resp(_safe_md_path(TRENDING_DIR, filename))

@app.get("/api/paper-notes")
def list_paper_notes():
    bundle = _get_notes_bundle()
    if bundle[3] is not None: return bundle[3]
    items = []
    for n in bundle[0]:
        with open(n["path"], encoding="utf-8") as f: m, _ = parse_frontmatter(f.read(2000))
        items.append({"id": n["id"], "filename": n["filename"], "category": n["category"], "title": m.get("title", n["filename"]),
                      "method_name": m.get("method_name", ""), "venue": m.get("venue", ""), "year": m.get("year", ""), "tags": m.get("tags", []), "created": m.get("created", "")})
    if isinstance(bundle, list): bundle[3] = items
    return items

@app.get("/api/paper-notes/{note_id:path}")
def get_paper_note(note_id: str):
    note = _find_paper_note(note_id)
    return _read_note_resp(note["path"] if note else None)

@app.get("/api/concepts")
def list_concepts():
    if not os.path.isdir(CONCEPTS_DIR): return []
    return [{"category_id": d, "name": _CAT_RE.sub("", d), "concepts": [{"name": f[:-3], "filename": f[:-3]} for f in sorted(os.listdir(dp)) if f.endswith(".md") and f != f"{d}.md"]}
            for d in sorted(os.listdir(CONCEPTS_DIR)) if os.path.isdir(dp := os.path.join(CONCEPTS_DIR, d))]

@app.get("/api/concepts/{category}/{filename}")
def get_concept(category: str, filename: str): return _read_note_resp(_safe_md_path(CONCEPTS_DIR, category, filename))

@app.get("/api/wikilink-index")
def wikilink_index(): return WIKILINK_INDEX


def _get_search_index():
    global _SEARCH_CACHE
    c_real = os.path.realpath(CONCEPTS_DIR)
    key = (DAILY_DIR, _NOTES_ROOT, CONCEPTS_DIR, _dir_sig(DAILY_DIR), _dir_sig(_NOTES_ROOT, c_real), _dir_sig(CONCEPTS_DIR))
    if _SEARCH_CACHE is not None and _SEARCH_CACHE[0] == key: return _SEARCH_CACHE[1]
    docs, chunks, offsets, pos = [], [], [], 0
    entries = [("note", n["id"], n["filename"], n["path"]) for n in discover_paper_notes()]
    for rtype, folder in (("daily", DAILY_DIR), ("concept", CONCEPTS_DIR)):
        if os.path.isdir(folder):
            for r, _, fs in os.walk(folder):
                for f in fs:
                    if f.endswith(".md") and not f.startswith("_"): entries.append((rtype, "", f[:-3], os.path.join(r, f)))
    for rtype, nid, stem, fpath in entries:
        try: text = pathlib.Path(fpath).read_text(encoding="utf-8")
        except OSError: continue
        meta, _ = parse_frontmatter(text)
        chunk = stem.lower() + "\x01" + text.lower() + "\x00"
        offsets.append(pos); docs.append((rtype, nid, stem, meta.get("title", stem), text, pos + len(stem) + 1))
        chunks.append(chunk); pos += len(chunk)
    _SEARCH_CACHE = (key, (idx := ("".join(chunks), offsets, docs)))
    return idx


@app.get("/api/search")
def search(q: str = Query("", min_length=1)):
    ql, qlen = q.lower(), len(q); blob, offsets, docs = _get_search_index()
    results, seen_doc, cur = [], set(), 0
    while len(results) < 50 and (hit := blob.find(ql, cur)) >= 0:
        di = bisect.bisect_right(offsets, hit) - 1
        if di not in seen_doc:
            seen_doc.add(di); rtype, nid, stem, title, text, body_off = docs[di]
            if hit < body_off and rtype != "note": results.append({"type": rtype, "filename": stem, "title": stem, "snippet": ""})
            else:
                bpos = (hit - body_off) if hit >= body_off else text.lower().find(ql)
                snip = text[max(0, bpos - 50):min(len(text), bpos + qlen + 80)].replace("\n", " ") if bpos >= 0 else ""
                results.append({"type": rtype, "filename": stem, "title": title, "snippet": snip, **({"id": nid} if rtype == "note" else {})})
        cur = offsets[di + 1] if di + 1 < len(offsets) else len(blob)
    return results


class ClaudeRequest(BaseModel):
    message: str


@app.post("/api/claude")
async def claude_chat(req: ClaudeRequest):
    sse = lambda obj: f"data: {json.dumps(obj)}\n\n"
    async def generate():
        try:
            proc = await asyncio.create_subprocess_exec(
                "claude", "-p", "--output-format", "stream-json", "--verbose", "--max-turns", "10", "--dangerously-skip-permissions",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=VAULT_PATH,
            )
            proc.stdin.write(req.message.encode()); proc.stdin.close(); last_t = time.time()
            async for raw in proc.stdout:
                if not (line := raw.decode().strip()): continue
                now = time.time()
                try: evt = json.loads(line)
                except json.JSONDecodeError: continue
                et = evt.get("type", "")
                if et == "assistant":
                    for b in evt.get("message", {}).get("content", []):
                        if not isinstance(b, dict): continue
                        if b.get("type") == "text" and b.get("text"): yield sse({"type": "text", "text": b["text"]})
                        elif b.get("type") == "tool_use":
                            tn, ti = b.get("name", ""), b.get("input", {}); det = ""
                            if tn in _TOOL_KEYS:
                                k, lim = _TOOL_KEYS[tn]; val = ti.get(k, "")
                                det = val.split("/")[-1] if lim == -1 else (val[:lim] if lim else val)
                            yield sse({"type": "tool", "tool": tn, "detail": det})
                elif et == "result": yield sse({"type": "result", "text": evt.get("result", ""), "done": True, "duration_ms": evt.get("duration_ms", 0), "cost_usd": evt.get("total_cost_usd", 0)})
                elif now - last_t > 3: yield sse({"type": "heartbeat", "event": et})
                last_t = now
            await proc.wait()
        except Exception as e: yield sse({"error": str(e), "done": True})
        yield 'data: {"done": true}\n\n'
    return StreamingResponse(generate(), media_type="text/event-stream")


if __name__ == "__main__":
    import uvicorn; uvicorn.run(app, host="0.0.0.0", port=8080)
