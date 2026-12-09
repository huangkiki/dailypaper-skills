#!/usr/bin/env python3
"""Shared config, temp paths, frontmatter parser, IO helpers, and optional C accelerator."""
from __future__ import annotations

import argparse, copy, csv, ctypes, hashlib, json, os, re, shutil, subprocess, sys
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "paths": {
        "obsidian_vault": "~/ObsidianVault", "paper_notes_folder": "论文笔记",
        "daily_papers_folder": "DailyPapers", "github_trending_folder": "GitHubTrending",
        "concepts_folder": "_概念", "zotero_db": "~/Zotero/zotero.sqlite", "zotero_storage": "~/Zotero/storage",
    },
    "daily_papers": {
        "keywords": [
            "reinforcement learning", "rlhf", "rlvr", "grpo", "rl infrastructure", "rl infra",
            "distributed rollout", "policy optimization", "verl", "slime", "areal", "world model",
            "jepa", "joint embedding predictive", "latent dynamics", "dexterous", "in-hand manipulation",
            "multi-finger", "robot hand", "hand simulation", "contact-rich", "differentiable simulation",
            "gpu simulation", "batched simulation", "superdex", "mjlab", "unlib", "unilab", "unisim",
            "mjbatch", "mujoco", "physics engine", "physics simulator", "robotics simulation",
            "simulation framework", "simulation engine", "rigid body", "soft body", "deformable simulation",
            "contact solver", "gpu physics", "parallel simulation", "newton", "isaac sim", "isaacsim", "physx", "genesis",
        ],
        "negative_keywords": ["medical imaging", "weather forecast", "climate prediction", "protein folding", "drug discovery", "speech synthesis", "music generation"],
        "domain_boost_keywords": ["rollout", "post-training", "reasoning", "contact dynamics", "sim-to-real", "sim2real", "physics simulation", "manipulation", "grasping"],
        "arxiv_categories": ["cs.RO", "cs.LG", "cs.AI", "cs.CL", "cs.DC", "cs.CV"],
        "min_score": 2, "top_n": 10, "candidate_pool_size": 30,
        "research_interests": [
            "Reinforcement learning for large language models: RLHF, RLVR, GRPO, policy optimization, reasoning and agent training.",
            "RL infrastructure: distributed training, rollout generation, inference/training scheduling, scalable RL systems such as verl, slime and AReaL.",
            "World models, especially the JEPA family: I-JEPA, V-JEPA, V-JEPA 2, joint-embedding predictive architectures and action-conditioned latent prediction.",
            "Dexterous manipulation tasks: multi-finger hand control, in-hand manipulation, grasping, contact-rich tasks and robot learning.",
            "Dexterous-hand physics simulation and sim-to-real: contact dynamics, differentiable simulation, GPU parallel environments and batched simulation.",
            "Physics simulation engines and emerging simulation infrastructure for robotics and embodied AI: rigid/soft-body dynamics, contact solvers, GPU parallel simulation, differentiable simulation and sim-to-real. Examples include MuJoCo, Newton, Isaac Sim, PhysX, Genesis, SuperDex, mjlab, unlib, UniLab and mjbatch. These are examples, not a whitelist: discover relevant new projects and ecosystem advances too.",
        ],
        "ranking": {"backend": "agent", "model": "jev-1.13.0", "batch_size": 30, "min_score": 2.0},
        "project_queries": [
            "\"physics simulation\" in:name,description", "\"physics engine\" in:name,description",
            "\"robot simulation\" in:name,description", "\"differentiable simulation\" in:name,description",
        ],
    },
    "automation": {"auto_refresh_indexes": True, "git_commit": False, "git_push": False},
}

_FM_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)
_INT_RE, _FLOAT_RE, _ARXIV_ID_RE = re.compile(r"-?\d+"), re.compile(r"-?\d+\.\d+"), re.compile(r"(\d{4}\.\d{4,5})")


def extract_arxiv_id(text: str) -> str: return m.group(1) if (m := _ARXIV_ID_RE.search(text)) else ""


def write_json_out(data: Any, output: Path | str | None = None) -> None:
    txt = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if output: Path(output).write_text(txt, encoding="utf-8")
    else:
        if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(txt)


def get_temp_dir() -> Path:
    d = Path(os.environ["DAILYPAPER_TEMP_DIR"]).expanduser() if os.environ.get("DAILYPAPER_TEMP_DIR") else ((Path.home() / "tmp") if sys.platform == "win32" else Path("/tmp"))
    d.mkdir(parents=True, exist_ok=True); return d


temp_dir = get_temp_dir
def temp_file_path(filename: str) -> Path: return get_temp_dir() / filename
def shared_config_path() -> Path: return Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "dailypaper-skills" / "user-config.json"


def _deep_merge(base: dict, override: dict) -> dict:
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict): _deep_merge(base[k], v)
        else: base[k] = v
    return base


@lru_cache(maxsize=1)
def load_user_config(config_dir: Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cdir = Path(config_dir) if config_dir is not None else Path(__file__).resolve().parent
    paths = [cdir / "user-config.json", cdir / "user-config.local.json", shared_config_path()]
    if explicit := os.environ.get("DAILYPAPER_CONFIG"):
        ep = Path(explicit).expanduser()
        if not ep.is_file(): raise FileNotFoundError(f"DAILYPAPER_CONFIG does not point to a file: {ep}")
        paths.append(ep)
    for p in paths:
        if not p.exists(): continue
        loaded = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict) or any(s in loaded and not isinstance(loaded[s], dict) for s in ("paths", "daily_papers", "automation")):
            raise ValueError(f"Invalid configuration object: {p}")
        _deep_merge(cfg, loaded)
    if os.environ.get("OBSIDIAN_VAULT_PATH"): cfg["paths"]["obsidian_vault"] = os.environ["OBSIDIAN_VAULT_PATH"]
    return cfg


def _expand(v: str) -> Path: return Path(v).expanduser()
def paths_config() -> dict: return load_user_config()["paths"]
def daily_papers_config() -> dict: return load_user_config()["daily_papers"]
def automation_config() -> dict:
    c = load_user_config()["automation"]
    return {**c, "git_push": False} if c.get("git_push") and not c.get("git_commit") else c
def obsidian_vault_path() -> Path: return _expand(paths_config()["obsidian_vault"])
def paper_notes_dir() -> Path: return obsidian_vault_path() / paths_config()["paper_notes_folder"]
def daily_papers_dir() -> Path: return obsidian_vault_path() / paths_config()["daily_papers_folder"]
def concepts_dir() -> Path: return paper_notes_dir() / paths_config()["concepts_folder"]
def zotero_db_path() -> Path: return _expand(paths_config()["zotero_db"])
def zotero_storage_dir() -> Path: return _expand(paths_config()["zotero_storage"])
def auto_refresh_indexes_enabled() -> bool: return bool(automation_config()["auto_refresh_indexes"])
def git_commit_enabled() -> bool: return bool(automation_config()["git_commit"])
def git_push_enabled() -> bool: return bool(automation_config()["git_push"])


@lru_cache(maxsize=1)
def load_fastcore():
    if os.environ.get("DAILYPAPER_NO_NATIVE") or sys.platform == "win32": return None
    src, cc = Path(__file__).resolve().parent / "_fastcore.c", shutil.which("gcc") or shutil.which("cc") or shutil.which("clang")
    if not src.is_file() or not cc: return None
    so_path = get_temp_dir() / f"dailypaper_fastcore_n_{hashlib.sha256(src.read_bytes()).hexdigest()[:12]}.so"
    if not so_path.is_file():
        tmp = so_path.with_suffix(f".{os.getpid()}.tmp.so")
        for flags in (("-O3", "-march=native"), ("-O3",)):
            try:
                subprocess.run([cc, *flags, "-shared", "-fPIC", str(src), "-o", str(tmp)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                tmp.replace(so_path); break
            except Exception: tmp.unlink(missing_ok=True)
        if not so_path.is_file(): return None
    try:
        lib = ctypes.CDLL(str(so_path))
        c_p, c_u8, c_i32, c_vp, c_cp = ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_uint8), ctypes.c_int32, ctypes.c_void_p, ctypes.c_char_p
        for name, at, rt in (
            ("ac_create", [c_p, c_u8, c_u8, c_i32], c_vp), ("ac_free", [c_vp], None),
            ("ac_has_any", [c_vp, c_cp, c_i32], c_i32), ("ac_has_half_substr", [c_vp, c_cp, c_i32], c_i32),
            ("ac_find_matching_lines", [c_vp, c_cp, c_i32, c_i32, ctypes.POINTER(c_i32), c_i32], c_i32),
            ("ac_score_paper", [c_vp, c_cp, c_i32, c_cp, c_i32, c_i32, c_i32], c_i32),
            ("html_top_method_tokens", [c_cp, c_i32, c_cp, c_i32], c_i32),
        ):
            fn = getattr(lib, name); fn.argtypes = at
            if rt is not None: fn.restype = rt
        return lib
    except OSError: return None


def build_ac(lib, pats: list[bytes], kinds: list[int] | None = None, wbs: list[int] | None = None):
    if lib is None or not (n := len(pats)): return None
    return lib.ac_create((ctypes.c_char_p * n)(*pats), (ctypes.c_uint8 * n)(*(kinds if kinds is not None else [1] * n)),
                         (ctypes.c_uint8 * n)(*(wbs if wbs is not None else [0] * n)), n)


def _strip_comment(raw: str) -> str:
    in_s = in_d = False
    for i, ch in enumerate(raw):
        if ch == "'" and not in_d: in_s = not in_s
        elif ch == '"' and not in_s: in_d = not in_d
        elif ch == "#" and not in_s and not in_d: return raw[:i].rstrip()
    return raw.rstrip()


def _parse_scalar(raw: str, typed: bool = False) -> Any:
    v = raw.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"): return v[1:-1]
    if typed:
        if (low := v.lower()) in ("true", "false"): return low == "true"
        if _INT_RE.fullmatch(v): return int(v)
        if _FLOAT_RE.fullmatch(v): return float(v)
    return v


def parse_frontmatter(content: str, *, typed: bool = False) -> tuple[dict[str, Any], str]:
    if not (m := _FM_RE.match(content)): return {}, content
    meta: dict[str, Any] = {}; list_key: str | None = None
    for line in m.group(1).splitlines():
        if not (s := line.strip()) or s.startswith("#"): continue
        if line[0] in (" ", "\t") and list_key and s.startswith("- "): meta[list_key].append(_parse_scalar(_strip_comment(s[2:]), typed)); continue
        list_key = None
        if ":" not in line: continue
        k, rv = line.split(":", 1); k = k.strip().strip('"')
        if not k: continue
        v = _strip_comment(rv).strip()
        if not v: meta[k] = []; list_key = k
        elif v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            meta[k] = [_parse_scalar(x, typed) for x in (next(csv.reader([inner], skipinitialspace=True)) if inner else []) if x.strip()]
        else: meta[k] = _parse_scalar(v, typed)
    return meta, content[m.end():]


def main() -> None:
    p = argparse.ArgumentParser(description="Print effective configuration and resolved runtime paths.")
    p.add_argument("--init", action="store_true"); cfg = copy.deepcopy(load_user_config())
    if p.parse_args().init:
        path = shared_config_path(); path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as f: json.dump(cfg, f, ensure_ascii=False, indent=2); f.write("\n")
            print(f"Created personal configuration: {path}")
        except FileExistsError: print(f"Existing configuration preserved: {path}")
        return
    cfg["automation"] = automation_config()
    for k in ("obsidian_vault", "zotero_db", "zotero_storage"): cfg["paths"][k] = str(_expand(cfg["paths"][k]))
    cfg["runtime"] = {"python": sys.executable, "temp_dir": str(get_temp_dir()), "shared_config": str(shared_config_path())}
    print(json.dumps(cfg, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
