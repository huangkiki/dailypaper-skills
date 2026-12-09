#!/usr/bin/env python3
"""Single-pass os.scandir MOC generator and shared CLI runner."""
from __future__ import annotations

import argparse, json, os
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable


@dataclass
class MOCSummary:
    root_dir: Path
    total_directories: int = 0
    created_files: int = 0
    updated_files: int = 0
    unchanged_files: int = 0
    indexed_notes: int = 0

    def to_dict(self) -> dict: return {**asdict(self), "root_dir": str(self.root_dir)}


def build_tree_mocs(
    *, vault_root: Path, root_dir: Path, title_prefix: str, intro: str,
    exclude_dir_names: Iterable[str] = (), output_language: str = "zh",
) -> MOCSummary:
    if output_language not in {"zh", "en"}: raise ValueError("output_language must be zh or en")
    root_dir.mkdir(parents=True, exist_ok=True)
    summary, excluded, en = MOCSummary(root_dir=root_dir), set(exclude_dir_names), output_language == "en"
    root_str = str(root_dir)
    root_rel = os.path.relpath(root_str, str(vault_root)).replace("\\", "/")
    root_pref = "" if root_rel == "." else f"{root_rel}/"
    tree: dict[str, tuple[list[tuple[str, str]], list[str]]] = {}
    order: list[tuple[str, str, str, str]] = []  # (abs_dir, name, rel_root, vault_pref)
    q = deque([(root_str, root_dir.name, "", root_pref)])
    while q:
        cur, name, rel_r, pref = q.popleft()
        order.append((cur, name, rel_r, pref))
        moc_name, subdirs, notes = f"{name}.md", [], []
        with os.scandir(cur) as it:
            for e in it:
                enm = e.name
                if enm[0] == ".": continue
                if e.is_dir():
                    if enm not in excluded: subdirs.append((e.path, enm))
                elif enm.endswith(".md") and enm != moc_name and e.is_file():
                    notes.append(enm[:-3])
        subdirs.sort(key=lambda x: x[1]); notes.sort()
        tree[cur] = (subdirs, notes)
        for sp, sn in subdirs: q.append((sp, sn, f"{rel_r}/{sn}" if rel_r else sn, f"{pref}{sn}/"))

    fm = "---\ntags: [MOC, auto-generated]\ngenerated_by: dailypaper-skills\n---\n"
    footer = ("## About this index\n\n- This index is generated automatically.\n- Run “refresh indexes” after adding, moving, or renaming notes.\n" if en
              else "## 说明\n\n- 这个目录页由脚本自动生成。\n- 你手动新增、移动或重命名笔记后，可以再运行一次“更新索引”。\n")
    for cur, name, rel_r, pref in order:
        subdirs, notes = tree[cur]
        summary.total_directories += 1; summary.indexed_notes += len(notes)
        display = (name.lstrip("_") or name) if (cur == root_str and name.startswith("_")) else name
        loc = (f"- Root directory: `{root_dir}`" if en else f"- 根目录：`{root_dir}`") if not rel_r else (
            f"- Current directory: `{rel_r}`" if en else f"- 当前目录：`{rel_r}`")
        lines = [f"# {title_prefix}{': ' if en else '：'}{display}", "", intro, "", loc, ""]
        if subdirs:
            lines.extend(["## Subdirectories" if en else "## 子目录", ""])
            for sp, sn in subdirs:
                sd, sn_notes = tree[sp]
                lines.append(f"- [[{pref}{sn}/{sn}|{sn}]]" + (f" · {len(sn_notes)} notes · {len(sd)} subdirectories" if en else f" · {len(sn_notes)} 篇笔记 · {len(sd)} 个子目录"))
            lines.append("")
        if notes:
            lines.extend(["## Notes in this directory" if en else "## 当前目录笔记", "", *(f"- [[{pref}{n}|{n}]]" for n in notes), ""])
        elif not subdirs:
            lines.extend(["## Notes in this directory" if en else "## 当前目录笔记", "", "- No content yet" if en else "- 暂无内容", ""])
        content = fm + "\n".join(lines) + "\n" + footer
        mp = os.path.join(cur, f"{name}.md")
        if not os.path.exists(mp):
            with open(mp, "w", encoding="utf-8") as f: f.write(content)
            summary.created_files += 1
        else:
            with open(mp, encoding="utf-8") as f: old = f.read()
            if old == content: summary.unchanged_files += 1
            else:
                with open(mp, "w", encoding="utf-8") as f: f.write(content)
                summary.updated_files += 1
    return summary


def run_moc_cli(*, description: str, vault_root: Path, root_dir: Path, titles: tuple[str, str], intros: tuple[str, str], exclude: Iterable[str] = ()) -> int:
    p = argparse.ArgumentParser(description=description); p.add_argument("--output-language", choices=("zh", "en"), default="zh")
    lang = p.parse_args().output_language; i = 1 if lang == "en" else 0
    print(json.dumps(build_tree_mocs(vault_root=vault_root, root_dir=root_dir, title_prefix=titles[i], intro=intros[i], exclude_dir_names=exclude, output_language=lang).to_dict(), ensure_ascii=False, indent=2))
    return 0
