#!/usr/bin/env python3
"""Selectively download unreachable images in Obsidian markdown notes."""
from __future__ import annotations

import asyncio, json, os, re, sys
from pathlib import Path

_SHARED_DIR = Path(__file__).resolve().parent.parent / "_shared"
if str(_SHARED_DIR) not in sys.path: sys.path.insert(0, str(_SHARED_DIR))
from user_config import extract_arxiv_id, temp_file_path

CURL_TIMEOUT, CONCURRENCY = 10, 5
_DUPE_PATH_RE = re.compile(r"(https://arxiv\.org/html/)(\d{4}\.\d{4,5}v\d+)/(?:\2/)+")
_IMG_MD_RE = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
_FM_IMG_RE = re.compile(r"^(image_source:\s*)online\s*$", re.MULTILINE)
_VALID_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}


def fix_duplicate_arxiv_paths(text: str) -> str: return _DUPE_PATH_RE.sub(r"\g<1>\2/", text)
def parse_note(text: str) -> list[dict]: return [{"full_match": m.group(0), "alt": m.group(1), "url": m.group(2), "start": m.start(), "end": m.end()} for m in _IMG_MD_RE.finditer(text)]
def get_method_name(note_path: Path) -> str: return note_path.stem
def update_frontmatter(text: str) -> str: return _FM_IMG_RE.sub(r"\1mixed", text, count=1)


def is_valid_image(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 1024: return False
    try:
        with open(path, "rb") as f: h = f.read(16)
        return h[:4] == b"\x89PNG" or h[:3] in (b"\xff\xd8\xff", b"GIF") or (h[:4] == b"RIFF" and h[8:12] == b"WEBP")
    except OSError: return False


async def _run_cmd(args: tuple[str, ...], timeout: int, capture: bool = False) -> bytes | None:
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return out if capture else b""
    except Exception: return None


async def check_url(url: str, sem: asyncio.Semaphore) -> bool:
    async with sem:
        out = await _run_cmd(("curl", "-sL", "-o", os.devnull, "-w", "%{http_code}|%{content_type}", "--max-time", str(CURL_TIMEOUT), url), CURL_TIMEOUT + 5, capture=True)
        code, _, ctype = (out.decode().strip() if out else "").partition("|")
        return code == "200" and (not ctype or "image" in ctype.lower())


async def download_image(url: str, dest: Path, sem: asyncio.Semaphore) -> bool:
    async with sem:
        ok = await _run_cmd(("curl", "-sL", "--max-time", str(CURL_TIMEOUT + 10), "-o", str(dest), url), CURL_TIMEOUT + 15) is not None and is_valid_image(dest)
        if not ok: dest.unlink(missing_ok=True)
        return ok


async def try_pdf_extract(arxiv_id: str, assets_dir: Path, method_name: str, fig_num: int, sem: asyncio.Semaphore) -> Path | None:
    if not arxiv_id: return None
    async with sem:
        pdf_path = temp_file_path(f"arxiv_{arxiv_id}.pdf")
        if not pdf_path.exists():
            await _run_cmd(("curl", "-sL", "--max-time", "30", "-o", str(pdf_path), f"https://arxiv.org/pdf/{arxiv_id}.pdf"), 35)
        if pdf_path.exists():
            await _run_cmd(("pdfimages", "-png", str(pdf_path), str(assets_dir / f"{method_name}_pdf_fig")), 30)
            large = [f for f in sorted(assets_dir.glob(f"{method_name}_pdf_fig-*.png")) if f.stat().st_size > 10240]
            if fig_num - 1 < len(large): return large[fig_num - 1]
    return None


async def process_note(note_path: Path) -> dict:
    text = note_path.read_text(encoding="utf-8")
    fixed_text, n_fixes = _DUPE_PATH_RE.subn(r"\g<1>\2/", text)
    if n_fixes:
        note_path.write_text(fixed_text, encoding="utf-8"); text = fixed_text
        print(f"Auto-fixed {n_fixes} duplicate arxiv path(s) in {note_path.name}")
    images = parse_note(text)
    if not images: return {"total": 0, "reachable": 0, "localized": 0, "failed": 0}

    method_name, assets_dir, sem = get_method_name(note_path), note_path.parent / "assets", asyncio.Semaphore(CONCURRENCY)
    reachable = await asyncio.gather(*(check_url(img["url"], sem) for img in images))
    replacements: dict[str, str] = {}; localized = failed = 0
    for i, (img, is_ok) in enumerate(zip(images, reachable), 1):
        if is_ok: continue
        ext = Path(img["url"]).suffix.lower()
        local_name = f"{method_name}_fig{i}{ext if ext in _VALID_EXTS else '.png'}"
        local_path = assets_dir / local_name; assets_dir.mkdir(parents=True, exist_ok=True)
        ok = await download_image(img["url"], local_path, sem)
        if not ok and (aid := extract_arxiv_id(img["url"])):
            if pdf_img := await try_pdf_extract(aid, assets_dir, method_name, i, sem):
                pdf_img.rename(local_path); ok = True
        if ok and local_path.exists() and local_path.stat().st_size > 1024:
            replacements[img["full_match"]] = f"![[{local_name}|600]]"; localized += 1
        else: local_path.unlink(missing_ok=True); failed += 1

    if replacements:
        for old, new in replacements.items(): text = text.replace(old, new)
        note_path.write_text(update_frontmatter(text), encoding="utf-8")
    return {"total": len(images), "reachable": sum(bool(r) for r in reachable), "localized": localized, "failed": failed}


def main() -> None:
    if len(sys.argv) < 2: print("Usage: python3 download_note_images.py <note.md>", file=sys.stderr); sys.exit(1)
    note_path = Path(sys.argv[1]).expanduser().resolve()
    if not note_path.exists(): print(f"File not found: {note_path}", file=sys.stderr); sys.exit(1)
    res = asyncio.run(process_note(note_path))
    print(f"\nSummary: {res['total']} images — {res['reachable']} reachable, {res['localized']} localized, {res['failed']} failed")
    print(json.dumps(res), file=sys.stderr)


if __name__ == "__main__":
    main()
