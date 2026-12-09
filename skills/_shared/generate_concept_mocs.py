#!/usr/bin/env python3
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from moc_builder import run_moc_cli
from user_config import concepts_dir, obsidian_vault_path

if __name__ == "__main__":
    raise SystemExit(run_moc_cli(
        description="Generate concept indexes", vault_root=obsidian_vault_path(), root_dir=concepts_dir(),
        titles=("概念目录页", "Concept index"),
        intros=("用于浏览概念笔记和对应分类入口。", "Browse concept notes and their categories."),
    ))
