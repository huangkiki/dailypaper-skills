#!/usr/bin/env python3
"""Install the complete skill bundle without dropping its shared dependencies."""
from __future__ import annotations

import argparse
import os
import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "skills"
AGENT_DIRS = {
    "agents": ".agents/skills", "claude": ".claude/skills", "codex": ".agents/skills",
    "cursor": ".cursor/skills", "copilot": ".copilot/skills", "gemini": ".gemini/skills",
    "opencode": ".config/opencode/skills", "openclaw": ".openclaw/skills",
}
PERSONAL_FILES = {"user-config.local.json", "collection_mapping.json"}


def bundle_files() -> Iterator[Path]:
    for path in sorted(SOURCE.rglob("*")):
        if not path.is_file(): continue
        rel = path.relative_to(SOURCE)
        if any(p.startswith(".") or p == "__pycache__" for p in rel.parts) or path.suffix == ".pyc" or path.name in PERSONAL_FILES: continue
        yield rel


def install(targets: Sequence[Path], *, update: bool = False, dry_run: bool = False) -> int:
    files, copies = list(bundle_files()), []
    for target in targets:
        resolved = target.resolve()
        if resolved == SOURCE or SOURCE in resolved.parents or resolved in SOURCE.parents:
            raise ValueError(f"Target overlaps the source bundle: {target}")
        for rel in files:
            dst = target / rel
            for p in (dst, *dst.parents):
                if p == target.parent: break
                if p.is_symlink(): raise ValueError(f"Refusing to overwrite a symlink: {p}")
                if p != dst and p.exists() and not p.is_dir(): raise ValueError(f"Expected a directory: {p}")
            if dst.exists():
                if not dst.is_file(): raise ValueError(f"Expected a file: {dst}")
                if rel == Path("_shared/user-config.json") or dst.read_bytes() == (SOURCE / rel).read_bytes(): continue
                if not update: raise ValueError(f"Existing file differs: {dst}. Use --update to replace bundle files.")
            copies.append((SOURCE / rel, dst))
    if not dry_run:
        for src, dst in copies: dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dst)
    return len(copies)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--agent", nargs="+", choices=AGENT_DIRS); g.add_argument("--target", type=Path)
    p.add_argument("--update", action="store_true"); p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    targets = ([args.target.expanduser().absolute()] if args.target is not None else list(dict.fromkeys(
        (Path(os.environ["XDG_CONFIG_HOME"]).expanduser() / "opencode/skills" if a == "opencode" and os.environ.get("XDG_CONFIG_HOME")
         else Path.home() / AGENT_DIRS[a]).absolute() for a in args.agent
    )))
    try: count = install(targets, update=args.update, dry_run=args.dry_run)
    except (OSError, ValueError) as exc: p.exit(1, f"Install failed: {exc}\n")
    for t in targets: print(f"{'Would install' if args.dry_run else 'Installed'} bundle: {t}")
    print(f"{'Planned' if args.dry_run else 'Copied'} {count} files; existing personal configuration preserved.")


if __name__ == "__main__":
    main()
