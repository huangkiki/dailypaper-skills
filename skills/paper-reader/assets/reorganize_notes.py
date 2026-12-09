#!/usr/bin/env python3
"""Auto-categorize paper notes by tags/title and sync Zotero collections."""
from __future__ import annotations

import os, re, shutil, sqlite3, sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parents[1] / "_shared"), str(_HERE)):
    if _p not in sys.path: sys.path.insert(0, _p)

from user_config import paper_notes_dir, parse_frontmatter as _parse_fm_str, zotero_db_path
from zotero_helper import collection_path_from_map, load_collections_map

PAPER_NOTES_ROOT, ZOTERO_DB = paper_notes_dir(), zotero_db_path()
CATEGORY_RULES = {
    "4-足式运动": ["legged-locomotion", "quadruped", "bipedal", "locomotion", "parkour", "walking", "humanoid-locomotion", "足式", "腿式"],
    "3-机器人策略": ["VLA", "imitation-learning", "manipulation", "grasping", "bi-manual", "teleoperation", "action-prediction", "embodied", "机器人策略", "移动操作", "mobile-manipulation"],
    "5-导航与定位": ["VLN", "navigation", "SLAM", "localization", "mapping", "path-planning", "visual-navigation", "导航", "定位"],
    "6-3D视觉": ["3DGS", "NeRF", "depth", "3D-vision", "reconstruction", "gaussian-splatting", "point-cloud", "mesh", "3D-generation", "novel-view", "depth-estimation", "PBD", "world-model"],
    "7-无人机": ["drone", "UAV", "quadrotor", "aerial", "MAV", "无人机", "飞行器"],
    "8-仿真器": ["simulation", "sim2real", "simulator", "synthetic-data", "domain-randomization", "仿真"],
    "9-规划与控制": ["planning", "control", "MPC", "trajectory", "motion-planning", "规划", "控制"],
    "2-强化学习": ["reinforcement-learning", "RL", "PPO", "SAC", "reward", "policy-gradient", "强化学习", "GRPO"],
    "1-生成模型": ["diffusion", "flow-matching", "generative", "GAN", "VAE", "autoregressive", "video-generation", "生成模型"],
    "10-深度学习基础": ["transformer", "CNN", "attention", "backbone", "pre-training", "VLM", "LLM", "foundation-model", "深度学习"],
    "11-物理仿真": ["physics", "dynamics", "contact", "friction", "deformable", "物理"],
    "12-Survey": ["survey", "review", "benchmark", "tutorial", "综述"],
}
_RULES_LOWER = tuple((cat, tuple(k.lower() for k in kws)) for cat, kws in CATEGORY_RULES.items())
ZOTERO_COLLECTION_MAP = {
    "1-生成模型": None, "2-强化学习": 31, "3-机器人策略": 36, "4-足式运动": 26, "5-导航与定位": 43, "6-3D视觉": 13,
    "7-无人机": None, "8-仿真器": 32, "9-规划与控制": None, "10-深度学习基础": 2, "11-物理仿真": 37, "12-Survey": None,
}
_ZCOL_RE = re.compile(r"^zotero_collection:.*$", re.MULTILINE)


def parse_simple_frontmatter(frontmatter: str) -> dict[str, Any]: return _parse_fm_str(f"---\n{frontmatter}\n---\n", typed=True)[0]
def get_collection_path(collections: dict[int, dict[str, int | None]], collection_id: int) -> str: return collection_path_from_map(collections, collection_id)


def parse_frontmatter(filepath: Path) -> dict[str, Any] | None:
    try: content = filepath.read_text(encoding="utf-8")
    except OSError: return None
    return (_parse_fm_str(content, typed=True)[0] or None) if content.startswith("---") else None


def determine_category(tags: list[str], title: str = "", rules: dict[str, list[str]] | None = None) -> str:
    if not tags: return "_待整理"
    table = tuple((c, tuple(k.lower() for k in ks)) for c, ks in rules.items()) if rules is not None else _RULES_LOWER
    tags_l, title_l, best_cat, best_key = [str(t).lower() for t in tags], title.lower(), "_待整理", (0, 0)
    for idx, (cat, kws) in enumerate(table):
        raw = sum((2 for kw in kws for t in tags_l if kw in t or t in kw), 0) + sum(1 for kw in kws if kw in title_l)
        if raw > 0 and (raw, -idx) > best_key: best_cat, best_key = cat, (raw, -idx)
    return best_cat


def get_all_notes() -> list[Path]:
    notes: list[Path] = []
    for root, dirs, files in os.walk(PAPER_NOTES_ROOT):
        dirs[:] = [d for d in dirs if d != "_概念"]
        notes.extend(Path(root) / f for f in files if f.endswith(".md"))
    return notes


def update_frontmatter_collection(filepath: Path, new_collection: str) -> None:
    try:
        content = filepath.read_text(encoding="utf-8")
        if "zotero_collection:" in content: content = _ZCOL_RE.sub(f"zotero_collection: {new_collection}", content)
        elif content.startswith("---") and (end := content.find("---", 3)) != -1: content = content[:end] + f"zotero_collection: {new_collection}\n" + content[end:]
        filepath.write_text(content, encoding="utf-8")
    except OSError as e: print(f"  更新 frontmatter 失败: {e}")


def resolve_collection_id(ref: str, collections: dict[int, dict], path_to_id: dict[str, int], name_to_ids: dict[str, list[int]]) -> int | None:
    if not (s := str(ref or "").strip()): return None
    if s.isdigit(): return int(s) if int(s) in collections else None
    if s in path_to_id: return path_to_id[s]
    matched = name_to_ids.get(s.rsplit("/", 1)[-1], [])
    return matched[0] if len(matched) == 1 else None


def update_zotero_collection(item_id: int, new_category: str, current_collection: str = "") -> str | None:
    if not (cid := ZOTERO_COLLECTION_MAP.get(new_category)) or not ZOTERO_DB.exists(): return None
    try:
        with sqlite3.connect(ZOTERO_DB, timeout=10) as conn:
            cols = load_collections_map(conn)
            p2id, n2ids = {collection_path_from_map(cols, k): k for k in cols}, {}
            for k, info in cols.items(): n2ids.setdefault(info["name"], []).append(k)
            prev_id = resolve_collection_id(current_collection, cols, p2id, n2ids)
            if not conn.execute("SELECT 1 FROM collectionItems WHERE collectionID=? AND itemID=?", (cid, item_id)).fetchone():
                conn.execute("INSERT INTO collectionItems (collectionID, itemID, orderIndex) VALUES (?, ?, 0)", (cid, item_id))
            if prev_id and prev_id != cid: conn.execute("DELETE FROM collectionItems WHERE collectionID=? AND itemID=?", (prev_id, item_id))
            return collection_path_from_map(cols, cid)
    except Exception as e: print(f"  更新 Zotero 失败: {e}"); return None


def reorganize_notes(dry_run: bool = True) -> list:
    moves = []
    for note in get_all_notes():
        if not (fm := parse_frontmatter(note)): continue
        cat = determine_category(fm.get("tags", []), fm.get("title", note.stem))
        if not str(note.relative_to(PAPER_NOTES_ROOT).parent).startswith(cat):
            moves.append((note, PAPER_NOTES_ROOT / cat / note.name, cat, fm.get("zotero_item_id"), fm.get("zotero_collection", "")))
    print(f"总计需要移动 {len(moves)} 篇笔记")
    if not dry_run:
        for old_p, new_p, cat, zid, cur_col in moves:
            new_p.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(old_p), str(new_p))
            update_frontmatter_collection(new_p, (update_zotero_collection(zid, cat, cur_col) if zid else None) or cat)
    return moves


def analyze_current_distribution() -> None:
    counts: dict[str, int] = {}
    for note in get_all_notes():
        if fm := parse_frontmatter(note):
            cat = determine_category(fm.get("tags", []), fm.get("title", note.stem)); counts[cat] = counts.get(cat, 0) + 1
    for cat, cnt in sorted(counts.items(), key=lambda x: -x[1]): print(f"  {cat}: {cnt} 篇")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    analyze_current_distribution() if arg == "--analyze" else reorganize_notes(dry_run=(arg != "--execute"))
