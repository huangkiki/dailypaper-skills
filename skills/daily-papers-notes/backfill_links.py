#!/usr/bin/env python3
"""Backfill paper note links and canonicalize diversion table wikilinks."""
from __future__ import annotations

import argparse, os, re, sys
from pathlib import Path

_SHARED_DIR = Path(__file__).resolve().parent.parent / "_shared"
if str(_SHARED_DIR) not in sys.path: sys.path.insert(0, str(_SHARED_DIR))
from user_config import paper_notes_dir, paths_config

_HDR_PREFIX_RE = re.compile(r"^\d+\.\s*")
_SECTION_RE = re.compile(r"^### \d+\. (.+)$", re.MULTILINE)
_NEXT_HDR_RE = re.compile(r"^#{1,3} ", re.MULTILINE)
_SOURCE_RE = re.compile(r"^- \*\*(来源|Source)\*\*:.*$", re.MULTILINE)
_EXISTING_NOTE_RE = re.compile(r"- 📒 \*\*(?:笔记|已有笔记|Note|Existing note)\*\*:")
_TABLE_RE = re.compile(r"^## (?:分流表|Reading priorities)$.+?(?=^##|\Z)", re.MULTILINE | re.DOTALL)


def scan_notes(notes_dir: Path | None = None) -> dict:
    notes_dir = notes_dir if notes_dir is not None else paper_notes_dir()
    if not notes_dir.exists(): return {}
    concepts_name = paths_config()["concepts_folder"]
    concepts_real = os.path.realpath(notes_dir / concepts_name)
    index: dict = {}
    stack = [(str(notes_dir), notes_dir.name)]
    while stack:
        cur, rel_dir = stack.pop()
        moc_name = f"{os.path.basename(cur)}.md"
        with os.scandir(cur) as it:
            for e in it:
                name = e.name
                if e.is_dir():
                    if name == concepts_name or (e.is_symlink() and os.path.realpath(e.path) == concepts_real): continue
                    stack.append((e.path, f"{rel_dir}/{name}"))
                elif name.endswith(".md") and name != moc_name and e.is_file():
                    stem = name[:-3]
                    index[stem.lower()] = {"name": stem, "path": Path(f"{rel_dir}/{name}")}
    return index


def extract_method_name_from_title(title: str) -> str:
    return _HDR_PREFIX_RE.sub("", title.split(":", 1)[0].strip()) if ":" in title else (title.split()[0] if title else "")


def match_papers_with_notes(content: str, notes_index: dict) -> list[dict]:
    matches = []
    for m in _SECTION_RE.finditer(content):
        nxt = _NEXT_HDR_RE.search(content, m.end())
        sec = content[m.start():nxt.start() if nxt else len(content)]
        sm = _SOURCE_RE.search(sec)
        if not sm or _EXISTING_NOTE_RE.search(sec): continue
        paper_title = m.group(1).strip()
        method = extract_method_name_from_title(paper_title)
        if hit := notes_index.get(method.lower()):
            matches.append({"paper_title": paper_title, "method_name": method, "note_name": hit["name"],
                            "note_label": "Note" if sm.group(1) == "Source" else "笔记",
                            "section_start": m.start(), "source_line_end": m.start() + sm.end()})
    return matches


def _apply_diversion_table(content: str, matches: list[dict]) -> str:
    tm = _TABLE_RE.search(content)
    if not tm: return content
    tbl = tm.group(0)
    for m in matches:
        if m["method_name"] != m["note_name"]:
            tbl = re.sub(rf"\[\[{re.escape(m['method_name'])}\]\]", f"[[{m['note_name']}]]", tbl, flags=re.IGNORECASE)
    return content[:tm.start()] + tbl + content[tm.end():]


def update_diversion_table(recommendation_path: Path, notes_index: dict, matches: list) -> None:
    content = recommendation_path.read_text(encoding="utf-8")
    updated = _apply_diversion_table(content, matches)
    if updated != content: recommendation_path.write_text(updated, encoding="utf-8")


def backfill_links(recommendation_path: Path, notes_index: dict) -> int:
    content = recommendation_path.read_text(encoding="utf-8")
    matches = match_papers_with_notes(content, notes_index)
    if not matches: return 0
    for m in reversed(matches):
        pos = m["source_line_end"]
        content = content[:pos] + f"\n- 📒 **{m['note_label']}**: [[{m['note_name']}]]" + content[pos:]
    recommendation_path.write_text(_apply_diversion_table(content, matches), encoding="utf-8")
    return len(matches)


def main() -> None:
    p = argparse.ArgumentParser(description="Backfill paper note links")
    p.add_argument("--recommendation", required=True); p.add_argument("--notes-dir")
    args = p.parse_args(); rec_path = Path(args.recommendation)
    if not rec_path.exists(): print(f"Error: Recommendation file not found: {rec_path}", file=sys.stderr); sys.exit(1)
    idx = scan_notes(Path(args.notes_dir) if args.notes_dir else None)
    print(f"Found {len(idx)} paper notes\nAdded {backfill_links(rec_path, idx)} note links to recommendation file")


if __name__ == "__main__":
    main()
