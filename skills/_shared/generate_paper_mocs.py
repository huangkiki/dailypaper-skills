#!/usr/bin/env python3
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from moc_builder import run_moc_cli
from user_config import obsidian_vault_path, paper_notes_dir, paths_config

if __name__ == "__main__":
    raise SystemExit(run_moc_cli(
        description="Generate paper indexes", vault_root=obsidian_vault_path(), root_dir=paper_notes_dir(),
        titles=("论文目录页", "Paper index"),
        intros=("用于浏览论文笔记、分类目录和子主题入口。", "Browse paper notes, categories, and subtopics."),
        exclude={paths_config()["concepts_folder"]},
    ))
