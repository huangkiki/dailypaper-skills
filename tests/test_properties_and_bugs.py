"""Property-based regression suite turning every historical bug fix,
discovered counterexample, and native-vs-Python equivalence invariant
into executable Hypothesis tests (compatible with both unittest and pytest).

Historical commits on origin/main covered:
  - 5880acd: backfill_links wikilink canonicalization & idempotence
  - 3898e03: download_note_images magic-byte & content-type validation
  - 11a4dea: cross-platform portability (no /dev/null, temp_file_path)
  - 06ae107: enrich_papers arXiv figure URL normalization (+ data:/javascript: rejection)
  - 1d0be72: Python 3.9 annotations compat & enrich_papers 2-arg CLI
  - 74666ce: duplicate arXiv path deduplication (+ idempotence on k-fold paths)
  - d12bdd9: README star-history chart working endpoint
  - 9392666: web-viewer categorized note discovery, ambiguous stems & path confinement
  - 10c9921: keyword word boundaries, Jev validation, git_push safety guard, merge_and_dedup
  - 50f7cfd: agent_ranker determinism & permutation invariance, bilingual MOC idempotence
  - 6c0dbf2 & eb32227: paper-reader critical verdict first contract
Plus formal invariants I1-I20 and differential Native C vs Pure-Python equivalence.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import importlib.util
import json
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

try:
    from hypothesis import given, settings, strategies as st

    HAS_HYPOTHESIS = True
except ImportError:
    HAS_HYPOTHESIS = False

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "_shared"))

import agent_ranker
import jev_ranker
import moc_builder
import user_config


def _load(name: str, rel: str):
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


fetch_mod = _load("prop_fetch", "skills/daily-papers/fetch_and_score.py")
enrich_mod = _load("prop_enrich", "skills/daily-papers/enrich_papers.py")
aff_mod = _load("prop_aff", "skills/daily-papers/extract_affiliations.py")
dl_mod = _load("prop_dl", "skills/daily-papers/download_note_images.py")
backfill_mod = _load("prop_backfill", "skills/daily-papers-notes/backfill_links.py")
hist_mod = _load("prop_hist", "skills/daily-papers-review/update_history.py")
daemon_mod = _load("prop_daemon", "skills/paper-reader/paper_daemon.py")
reorg_mod = _load("prop_reorg", "skills/paper-reader/assets/reorganize_notes.py")
viewer_mod = _load("prop_viewer", "web-viewer/app.py")


class StaticAndBugRegressionTests(unittest.TestCase):
    def test_casefold_consistency_in_score_paper(self):
        orig = list(fetch_mod.KEYWORDS)
        try:
            fetch_mod.KEYWORDS = ["straße"]
            fetch_mod._invalidate_scorer_cache()
            self.assertGreaterEqual(fetch_mod.score_paper({"title": "STRAẞE", "abstract": ""}), 3)
        finally:
            fetch_mod.KEYWORDS = orig
            fetch_mod._invalidate_scorer_cache()

    def test_paper_daemon_exact_match_beats_substring_and_handles_cycles(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "z.sqlite"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE collections (collectionID INTEGER, collectionName TEXT, parentCollectionID INTEGER)")
            conn.executemany(
                "INSERT INTO collections VALUES (?, ?, ?)",
                [(1, "VLA-Experiments", None), (2, "VLA", None), (10, "CycleA", 11), (11, "CycleB", 10)],
            )
            conn.commit()
            conn.close()
            cid, path = daemon_mod.get_collection_id_and_path(str(db), "VLA")
            self.assertEqual((cid, path), (2, "VLA"))
            self.assertEqual(set(daemon_mod.get_all_child_collections(str(db), 10)), {10, 11})
            cid_c, path_c = daemon_mod.get_collection_id_and_path(str(db), "CycleA")
            self.assertEqual(cid_c, 10)
            self.assertIn("CycleA", path_c)

    def test_fastcore_overflow_guards_fall_back_safely(self):
        lib = user_config.load_fastcore()
        if lib is None:
            return
        self.assertIsNone(user_config.build_ac(lib, [b"a"] * 32001))
        many_nodes = [f"p{i:04d}_".encode("ascii") + b"x" * 70 for i in range(1000)]
        self.assertIsNone(user_config.build_ac(lib, many_nodes))
        all_bytes = user_config.build_ac(lib, [bytes([b]) for b in range(1, 256)])
        self.assertIsNotNone(all_bytes)
        lib.ac_free(all_bytes)

    def test_static_all_production_python_portable_and_py39_annotations(self):
        prod_files = [p for p in ROOT.rglob("*.py") if "tests" not in p.parts and ".git" not in p.parts]
        for path in prod_files:
            src = path.read_text(encoding="utf-8")
            self.assertNotIn('"/dev/null"', src, f"Hardcoded /dev/null in {path}")
            self.assertNotIn("'/dev/null'", src, f"Hardcoded /dev/null in {path}")
            tree = ast.parse(src, filename=str(path))
            has_future_ann = any(
                isinstance(node, ast.ImportFrom)
                and node.module == "__future__"
                and any(alias.name == "annotations" for alias in node.names)
                for node in tree.body
            )
            uses_pep604 = any(
                any(isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr) for sub in ast.walk(ann))
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                for ann in (
                    [a.annotation for a in node.args.args + node.args.kwonlyargs if a.annotation]
                    + ([node.returns] if node.returns else [])
                )
            )
            if uses_pep604:
                self.assertTrue(has_future_ann, f"Missing `from __future__ import annotations` in {path}")

    def test_commit_1d0be72_enrich_papers_two_arg_cli(self):
        with tempfile.TemporaryDirectory() as td:
            inp, outp = Path(td) / "in.json", Path(td) / "out.json"
            inp.write_text("[]", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ROOT / "skills/daily-papers/enrich_papers.py"), str(inp), str(outp)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(json.loads(outp.read_text(encoding="utf-8")), [])

    def test_commit_d12bdd9_readme_star_history_endpoint(self):
        for rel in ("README.md", "README.zh-CN.md", "README.en.md"):
            p = ROOT / rel
            if p.exists():
                self.assertNotIn("api.star-history.com/svg", p.read_text(encoding="utf-8"))

    def test_paper_reader_templates_and_skills_enforce_verdict_first(self):
        for rel, verdict_tok, body_tok in (
            ("skills/paper-reader/assets/paper-note-template.md", "锐评", "## 方法"),
            ("skills/paper-reader/assets/paper-note-template.en.md", "Critical", "## Method"),
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            v_pos = text.find(verdict_tok)
            b_pos = text.find(body_tok)
            self.assertNotEqual(v_pos, -1, f"Missing verdict marker in {rel}")
            if b_pos != -1:
                self.assertLess(v_pos, b_pos, f"Verdict must appear before {body_tok} in {rel}")
        for rel in ("skills/paper-reader/SKILL.md", "skills/paper-reader/SKILL.en.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertTrue(any(tok in text for tok in ("锐评", "Critical", "critique", "verdict")))


if HAS_HYPOTHESIS:
    ARXIV_ID_ST = st.builds(
        lambda yy, mm, num: f"{yy:02d}{mm:02d}.{num:05d}",
        st.integers(20, 29),
        st.integers(1, 12),
        st.integers(1, 99999),
    )
    ASCII_WORD_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=2, max_size=12)
    METHOD_NAME_ST = st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{2,14}", fullmatch=True)

    class PropertyRegressionTests(unittest.TestCase):
        @settings(max_examples=80)
        @given(
            header=st.sampled_from([b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xe0", b"GIF89a", b"RIFF1234WEBP"]),
            pad_len=st.integers(min_value=0, max_value=4096),
        )
        def test_prop_valid_image_magic_bytes_and_size(self, header: bytes, pad_len: int):
            payload = header + b"\x00" * pad_len
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "img.png"
                p.write_bytes(payload)
                self.assertEqual(dl_mod.is_valid_image(p), len(payload) >= 1024)

        @settings(max_examples=80)
        @given(body=st.text(min_size=1024, max_size=4096))
        def test_prop_html_page_never_accepted_as_valid_image(self, body: str):
            html_bytes = ("<!DOCTYPE html><html><body>" + body + "</body></html>").encode("utf-8")
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "fake.png"
                p.write_bytes(html_bytes)
                self.assertFalse(dl_mod.is_valid_image(p))

        @settings(max_examples=60)
        @given(
            code=st.sampled_from(["200", "301", "403", "404", "500", "000"]),
            ctype=st.sampled_from(["image/png", "image/jpeg", "IMAGE/WEBP", "text/html; charset=utf-8", "application/json", ""]),
        )
        def test_prop_check_url_content_type_and_status_gate(self, code: str, ctype: str):
            orig = dl_mod._run_cmd

            async def fake_run(*_args, **_kwargs):
                return f"{code}|{ctype}".encode("utf-8")

            dl_mod._run_cmd = fake_run
            try:
                ok = asyncio.run(dl_mod.check_url("https://example.com/x.png", asyncio.Semaphore(1)))
                expected = (code == "200") and (not ctype or "image" in ctype.lower())
                self.assertEqual(ok, expected)
            finally:
                dl_mod._run_cmd = orig

        @settings(max_examples=80)
        @given(
            aid=ARXIV_ID_ST,
            ver=st.integers(1, 5),
            reps=st.integers(1, 6),
            fname=st.from_regex(r"[a-zA-Z0-9_/-]{1,20}\.(png|jpg)", fullmatch=True),
        )
        def test_prop_fix_duplicate_arxiv_paths_idempotent_and_exact(self, aid: str, ver: int, reps: int, fname: str):
            seg = f"{aid}v{ver}/"
            text = f"before ![](https://arxiv.org/html/{seg * reps}{fname}) after"
            expected = f"before ![](https://arxiv.org/html/{seg}{fname}) after"
            once = dl_mod.fix_duplicate_arxiv_paths(text)
            twice = dl_mod.fix_duplicate_arxiv_paths(once)
            self.assertEqual(once, expected)
            self.assertEqual(twice, once)

        @settings(max_examples=80)
        @given(
            aid=ARXIV_ID_ST,
            ver=st.integers(1, 4),
            kind=st.sampled_from(["abs", "root", "prefixed", "relative", "data", "js", "icon"]),
            fname=st.from_regex(r"[a-zA-Z0-9_-]{2,12}\.png", fullmatch=True),
        )
        def test_prop_extract_figure_url_well_formed(self, aid: str, ver: int, kind: str, fname: str):
            if kind == "abs":
                src = f"https://example.com/{fname}"
            elif kind == "root":
                src = f"/html/{aid}v{ver}/{fname}"
            elif kind == "prefixed":
                src = f"{aid}v{ver}/{fname}"
            elif kind == "relative":
                src = f"figs/{fname}"
            elif kind == "data":
                src = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
            elif kind == "js":
                src = "javascript:alert(1)"
            else:
                src = f"icons/orcid_logo_{fname}"

            html = f'<figure><img src="{src}"/></figure>'
            out = enrich_mod.extract_figure_url(html, f"{aid}v{ver}")
            if kind in ("data", "js", "icon"):
                self.assertEqual(out, "")
            else:
                self.assertTrue(out.startswith("https://"))
                self.assertNotIn(f"{aid}v{ver}/{aid}v{ver}/", out)
                self.assertNotIn("data:", out)

        @settings(max_examples=40)
        @given(filler=st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", min_size=120, max_size=260))
        def test_prop_extract_method_summary_never_crosses_headers(self, filler: str):
            html = (
                "<h2>1. Introduction</h2><p>Our Method solves control.</p>"
                f"<h2>2. Experiments</h2><p>EXPMARKER {filler}.</p>"
            )
            out = enrich_mod.extract_method_summary(html)
            self.assertNotIn("EXPMARKER", out)

        @settings(max_examples=100)
        @given(
            kw=ASCII_WORD_ST,
            prefix=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=4),
            suffix=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=4),
        )
        def test_prop_ascii_alnum_keyword_respects_word_boundaries(self, kw: str, prefix: str, suffix: str):
            self.assertFalse(fetch_mod.keyword_matches(kw, prefix + kw))
            self.assertFalse(fetch_mod.keyword_matches(kw, kw + suffix))
            self.assertFalse(fetch_mod.keyword_matches(kw, prefix + kw + suffix))
            self.assertTrue(fetch_mod.keyword_matches(kw, f"pre {kw} post"))

        @settings(max_examples=60)
        @given(
            neg=st.sampled_from(fetch_mod.NEGATIVE_KEYWORDS),
            pos=st.sampled_from(fetch_mod.KEYWORDS),
            upvotes=st.integers(0, 500),
            is_trending=st.booleans(),
        )
        def test_prop_negative_keyword_always_dominates(self, neg: str, pos: str, upvotes: int, is_trending: bool):
            paper = {"title": f"{pos} {neg}", "abstract": f"{pos} manipulation grasping", "hf_upvotes": upvotes}
            self.assertEqual(fetch_mod.score_paper(paper, is_trending=is_trending), -999)

        @settings(max_examples=60)
        @given(upvotes=st.integers(0, 1000))
        def test_prop_irrelevant_trending_cannot_pass_min_score(self, upvotes: int):
            paper = {"title": "Unrelated Gastronomy", "abstract": "Cooking recipes with zero AI terms.", "hf_upvotes": upvotes}
            self.assertLess(fetch_mod.score_paper(paper, is_trending=True), fetch_mod.MIN_SCORE)

        @settings(max_examples=20)
        @given(git_commit=st.booleans(), git_push=st.booleans())
        def test_prop_automation_git_push_requires_git_commit(self, git_commit: bool, git_push: bool):
            with tempfile.TemporaryDirectory() as td:
                cfg_file = Path(td) / "cfg.json"
                cfg_file.write_text(json.dumps({"automation": {"git_commit": git_commit, "git_push": git_push}}), encoding="utf-8")
                orig_env = user_config.os.environ.get("DAILYPAPER_CONFIG")
                try:
                    user_config.os.environ["DAILYPAPER_CONFIG"] = str(cfg_file)
                    user_config.load_user_config.cache_clear()
                    auto = user_config.automation_config()
                    self.assertFalse(auto["git_push"] and not auto["git_commit"])
                    self.assertEqual(auto["git_push"], git_commit and git_push)
                finally:
                    if orig_env is None:
                        user_config.os.environ.pop("DAILYPAPER_CONFIG", None)
                    else:
                        user_config.os.environ["DAILYPAPER_CONFIG"] = orig_env
                    user_config.load_user_config.cache_clear()

        @settings(max_examples=60)
        @given(
            score=st.one_of(
                st.floats(min_value=-10.0, max_value=10.0, allow_nan=False, allow_infinity=False),
                st.sampled_from([float("nan"), float("inf"), float("-inf")]),
            ),
            conf=st.one_of(
                st.floats(min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False),
                st.sampled_from([float("nan"), float("inf"), float("-inf")]),
            ),
            prob_sum_delta=st.floats(min_value=-0.5, max_value=0.5, allow_nan=False, allow_infinity=False),
        )
        def test_prop_jev_validate_response_strict_bounds(self, score: float, conf: float, prob_sum_delta: float):
            payload = jev_ranker.build_request([{"title": "T", "abstract": "A"}], ["robotics"], jev_ranker.DEFAULT_MODEL)
            p0 = max(0.0, min(1.0, 1.0 + prob_sum_delta))
            probs = {"0": p0, "1": 0.0, "2": 0.0, "3": 0.0, "4": 0.0}
            resp = {
                "model": jev_ranker.DEFAULT_MODEL,
                "answers": {"paper_0": {"type": "score", "score": score, "confidence": conf, "probabilities": probs}},
                "usage": {"input_tokens": 10, "output_tokens": 2},
            }
            valid = (
                jev_ranker.is_finite_range(score, 0, 4)
                and jev_ranker.is_finite_range(conf, 0, 1)
                and abs(p0 - 1.0) <= 0.025
            )
            if valid:
                jev_ranker.validate_response(payload, resp)
            else:
                with self.assertRaises(ValueError):
                    jev_ranker.validate_response(payload, resp)

        @settings(max_examples=40)
        @given(
            n_new=st.integers(0, 25),
            n_hist=st.integers(0, 25),
            top_n=st.integers(1, 30),
            is_weekend=st.booleans(),
        )
        def test_prop_merge_and_dedup_respects_cap_and_backfill(self, n_new: int, n_hist: int, top_n: int, is_weekend: bool):
            target_date = date(2026, 12, 12) if is_weekend else date(2026, 12, 9)
            with tempfile.TemporaryDirectory() as td:
                hpath = Path(td) / ".history.json"
                hist_records = [{"id": f"2612.{i:05d}", "date": "2026-12-01", "title": f"H{i}"} for i in range(n_hist)]
                hpath.write_text(json.dumps(hist_records), encoding="utf-8")
                arxiv = [
                    {"url": f"https://arxiv.org/abs/2612.{i:05d}", "title": f"P{i}", "abstract": "", "score": 5 + (i % 7), "source": "arxiv"}
                    for i in range(n_hist + n_new)
                ]
                orig_h, orig_d = fetch_mod.HISTORY_PATH, fetch_mod.DAILYPAPERS_DIR
                try:
                    fetch_mod.HISTORY_PATH = hpath
                    fetch_mod.DAILYPAPERS_DIR = Path(td)
                    out = fetch_mod.merge_and_dedup([], arxiv, target_date, days=1, top_n=top_n)
                    self.assertTrue(0 <= len(out) <= top_n)
                    self.assertTrue(all(p["score"] >= fetch_mod.MIN_SCORE for p in out))
                    if n_new >= min(20, top_n):
                        self.assertTrue(all(not p.get("is_re_recommend") for p in out))
                finally:
                    fetch_mod.HISTORY_PATH, fetch_mod.DAILYPAPERS_DIR = orig_h, orig_d

        @settings(max_examples=60)
        @given(
            scores=st.lists(st.floats(min_value=0.0, max_value=4.0, allow_nan=False, allow_infinity=False), min_size=1, max_size=12),
            kw_scores=st.lists(st.integers(min_value=0, max_value=30), min_size=12, max_size=12),
            top_n=st.integers(min_value=1, max_value=15),
            min_score=st.floats(min_value=0.0, max_value=4.0, allow_nan=False, allow_infinity=False),
            perm_seed=st.integers(0, 1000),
        )
        def test_prop_agent_ranker_deterministic_threshold_and_cap(self, scores, kw_scores, top_n, min_score, perm_seed):
            cfg = copy.deepcopy(user_config.DEFAULT_CONFIG["daily_papers"])
            cfg["ranking"]["min_score"] = min_score
            papers = [
                {"url": f"https://arxiv.org/abs/2612.{i:05d}", "title": f"P{i}", "abstract": "text", "score": kw_scores[i]}
                for i in range(len(scores))
            ]
            req = agent_ranker.prepare_request(papers, cfg, top_n)
            rows = [{"id": i, "score": scores[i], "reason": f"evidence {i}"} for i in range(len(scores))]
            rows_perm = list(rows)
            random.Random(perm_seed).shuffle(rows_perm)

            sel1, rep1 = agent_ranker.apply_scores(req, {"run_id": req["run_id"], "scores": rows})
            sel2, _ = agent_ranker.apply_scores(req, {"run_id": req["run_id"], "scores": rows_perm})

            self.assertEqual([p["url"] for p in sel1], [p["url"] for p in sel2])
            self.assertLessEqual(len(sel1), min(len(papers), top_n))
            self.assertTrue(all(p["agent"]["score"] >= min_score for p in sel1))
            self.assertTrue(all(0 <= p["score"] <= 100 for p in sel1))
            keys = [(-p["agent"]["score"], -p["keyword_score"], p["url"]) for p in sel1]
            self.assertEqual(keys, sorted(keys))
            self.assertEqual(rep1["selected_count"], len(sel1))

        @settings(max_examples=30)
        @given(n_notes=st.integers(0, 8), lang=st.sampled_from(["zh", "en"]))
        def test_prop_moc_builder_idempotent_both_languages(self, n_notes: int, lang: str):
            with tempfile.TemporaryDirectory() as td:
                vault = Path(td)
                root = vault / "Notes"
                sub = root / "Sub"
                sub.mkdir(parents=True)
                for i in range(n_notes):
                    (sub / f"Note{i}.md").write_text(f"# Note{i}\n", encoding="utf-8")
                s1 = moc_builder.build_tree_mocs(vault_root=vault, root_dir=root, title_prefix="MOC", intro="Intro", output_language=lang)
                s2 = moc_builder.build_tree_mocs(vault_root=vault, root_dir=root, title_prefix="MOC", intro="Intro", output_language=lang)
                self.assertEqual(s1.indexed_notes, n_notes)
                self.assertEqual((s2.created_files, s2.updated_files, s2.unchanged_files), (0, 0, s2.total_directories))

        @settings(max_examples=40)
        @given(method=METHOD_NAME_ST, english=st.booleans())
        def test_prop_backfill_idempotent_and_canonicalizes_table(self, method: str, english: bool):
            heading = "Reading priorities" if english else "分流表"
            src_label = "Source" if english else "来源"
            note_label = "Note" if english else "笔记"
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                notes = root / "Notes"
                notes.mkdir()
                (notes / f"{method}.md").write_text("# Note\n", encoding="utf-8")
                rec = root / "rec.md"
                rec.write_text(
                    f"## {heading}\n\n| Tier | Papers |\n|---|---|\n"
                    f"| 🔥 | [[{method.lower()}]] (good) |\n\n"
                    f"## Section\n\n### 1. {method.lower()}: Full Paper Title\n"
                    f"- **{src_label}**: arXiv\n",
                    encoding="utf-8",
                )
                idx = backfill_mod.scan_notes(notes)
                c1 = backfill_mod.backfill_links(rec, idx)
                after1 = rec.read_text(encoding="utf-8")
                c2 = backfill_mod.backfill_links(rec, idx)
                after2 = rec.read_text(encoding="utf-8")

                self.assertEqual((c1, c2), (1, 0))
                self.assertEqual(after1, after2)
                self.assertIn(f"- 📒 **{note_label}**: [[{method}]]", after1)
                self.assertIn(f"[[{method}]]", after1.split("## Section")[0])

        @settings(max_examples=40)
        @given(
            stem=METHOD_NAME_ST,
            traversal=st.sampled_from(["../secret", "../../secret", "sub/../../secret"]),
        )
        def test_prop_web_viewer_confines_all_endpoints_and_handles_ambiguity(self, stem: str, traversal: str):
            with tempfile.TemporaryDirectory() as td:
                vault = Path(td)
                (vault / "secret.md").write_text("SECRET", encoding="utf-8")
                daily, trending = vault / "DailyPapers", vault / "GitHubTrending"
                notes_root, concepts = vault / "论文笔记", vault / "论文笔记" / "_概念"
                for d in (daily, trending, notes_root / "CatA", notes_root / "CatB", concepts / "1-Base"):
                    d.mkdir(parents=True, exist_ok=True)
                (notes_root / "CatA" / f"{stem}.md").write_text("A", encoding="utf-8")
                (notes_root / "CatB" / f"{stem}.md").write_text("B", encoding="utf-8")
                (notes_root / "CatA" / "CatA.md").write_text("MOC", encoding="utf-8")

                orig = {k: getattr(viewer_mod, k) for k in ("VAULT_PATH", "DAILY_DIR", "TRENDING_DIR", "_NOTES_ROOT", "NOTES_DIR", "CONCEPTS_DIR", "WIKILINK_INDEX")}
                try:
                    viewer_mod.VAULT_PATH, viewer_mod.DAILY_DIR, viewer_mod.TRENDING_DIR = str(vault), str(daily), str(trending)
                    viewer_mod._NOTES_ROOT, viewer_mod.NOTES_DIR, viewer_mod.CONCEPTS_DIR = str(notes_root), str(notes_root / "_待整理"), str(concepts)
                    viewer_mod.build_wikilink_index()

                    self.assertEqual(viewer_mod.get_daily_paper(traversal), {"error": "not found"})
                    self.assertEqual(viewer_mod.get_github_trending(traversal), {"error": "not found"})
                    self.assertEqual(viewer_mod.get_concept("..", "secret"), {"error": "not found"})
                    self.assertEqual(viewer_mod.get_paper_note(stem), {"error": "not found"})
                    self.assertNotIn(stem, viewer_mod.WIKILINK_INDEX)
                    self.assertIn(f"CatA/{stem}", viewer_mod.WIKILINK_INDEX)
                    self.assertIn(f"CatB/{stem}", viewer_mod.WIKILINK_INDEX)
                    self.assertTrue(all(n["filename"] != "CatA" for n in viewer_mod.discover_paper_notes()))
                finally:
                    for k, v in orig.items():
                        setattr(viewer_mod, k, v)

        @settings(max_examples=40)
        @given(n_rules=st.integers(min_value=105, max_value=160))
        def test_prop_reorganize_category_priority_sound_beyond_100_rules(self, n_rules: int):
            rules = {f"Cat{i:03d}": [f"kw{i:03d}"] for i in range(n_rules)}
            rules[f"Cat{n_rules - 1:03d}"] = ["alpha", "beta"]
            rules["Cat000"] = ["gamma"]
            chosen = reorg_mod.determine_category(["unrelated"], title="gamma alpha beta", rules=rules)
            self.assertEqual(chosen, f"Cat{n_rules - 1:03d}")

        @settings(max_examples=50, deadline=None)
        @given(existing_dates=st.lists(st.integers(0, 60), min_size=1, max_size=8), new_offset=st.integers(0, 15))
        def test_prop_update_history_dedup_earliest_and_retention(self, existing_dates, new_offset):
            today = date(2026, 12, 9)
            new_date = (today - timedelta(days=new_offset)).isoformat()
            cutoff = (today - timedelta(days=new_offset + 30)).isoformat()
            with tempfile.TemporaryDirectory() as td:
                hfile = Path(td) / ".history.json"
                orig_hfile = hist_mod.HISTORY_FILE
                try:
                    hist_mod.HISTORY_FILE = hfile
                    seed = [{"id": "2612.00001", "date": (today - timedelta(days=d)).isoformat(), "title": f"t{d}"} for d in existing_dates]
                    hfile.write_text(json.dumps(seed), encoding="utf-8")
                    hist_mod.update_history([{"id": "2612.00001", "title": "new"}], new_date)
                    out = json.loads(hfile.read_text(encoding="utf-8"))
                    self.assertEqual(len(out), len({h["id"] for h in out}))
                    expected_min = min([s["date"] for s in seed] + [new_date])
                    if expected_min >= cutoff:
                        self.assertEqual(len(out), 1)
                        self.assertEqual(out[0]["date"], expected_min)
                    else:
                        self.assertEqual(len(out), 0)
                finally:
                    hist_mod.HISTORY_FILE = orig_hfile

        @settings(max_examples=50)
        @given(hour=st.integers(0, 99), minute=st.integers(0, 99))
        def test_prop_parse_reset_wait_seconds_never_crashes(self, hour: int, minute: int):
            res = daemon_mod.parse_reset_wait_seconds(f"resets {hour}:{minute:02d} (UTC)")
            self.assertTrue(res is None or 60 <= res <= 86400)

        @settings(max_examples=100)
        @given(
            title=st.lists(st.sampled_from(["dexterous", "rlhf", "medical imaging", "mujoco", "world", "model", "newton", "foo_bar", "isaacsim", "rollout", "plain"]), min_size=1, max_size=6).map(" ".join),
            abstract=st.lists(st.sampled_from(["model", "grasping", "manipulation", "grpo", "weather forecast", "contact-rich", "jepa", "sim-to-real", "alpha"]), min_size=0, max_size=8).map(" ".join),
            is_trending=st.booleans(),
            upvotes=st.integers(0, 50),
        )
        def test_prop_native_equals_pure_python_score_paper(self, title: str, abstract: str, is_trending: bool, upvotes: int):
            paper = {"title": title, "abstract": abstract, "hf_upvotes": upvotes}
            native_score = fetch_mod.score_paper(paper, is_trending=is_trending)
            orig_fn = fetch_mod._SC_FN
            try:
                fetch_mod._SC_FN = None
                py_score = fetch_mod.score_paper(paper, is_trending=is_trending)
            finally:
                fetch_mod._SC_FN = orig_fn
            self.assertEqual(native_score, py_score)

        @settings(max_examples=60)
        @given(
            insts=st.lists(st.sampled_from(["Stanford University", "NVIDIA Research", "MIT CSAIL", "Intel Labs", "UC Berkeley", "Meta AI", "Stanford"]), min_size=1, max_size=4),
            extra=st.sampled_from(["Alice Smith, Bob Jones", "1 Stanford University, 2 NVIDIA Research", "We present a novel method.", "intellect and fairness"]),
        )
        def test_prop_native_equals_pure_python_affiliations_and_antichain(self, insts: list[str], extra: str):
            pdf_txt = "Paper Title\nAlice Smith, Bob Jones\n" + "\n".join(insts) + f"\n{extra}\nAbstract\nBody text here."
            native_res = aff_mod.extract_affiliations(pdf_txt)
            orig_h, orig_f = aff_mod._AC_HAS_ANY, aff_mod._AC_FIND_LINES
            try:
                aff_mod._AC_HAS_ANY = aff_mod._AC_FIND_LINES = None
                py_res = aff_mod.extract_affiliations(pdf_txt)
            finally:
                aff_mod._AC_HAS_ANY, aff_mod._AC_FIND_LINES = orig_h, orig_f
            self.assertEqual(native_res, py_res)
            for i, a in enumerate(native_res):
                for j, b in enumerate(native_res):
                    if i != j:
                        self.assertNotIn(a.lower(), b.lower())

        @settings(max_examples=50)
        @given(phrase=st.sampled_from(["real robot deployment", "hardware experiment", "purely simulation study", "deployed on Spot", "no match here"]))
        def test_prop_native_equals_pure_python_real_world(self, phrase: str):
            html = f"<html><body><p>We evaluate {phrase} in benchmarks.</p></body></html>"
            nat = enrich_mod.extract_has_real_world(html)
            orig = enrich_mod._RW_FN
            try:
                enrich_mod._RW_FN = None
                py = enrich_mod.extract_has_real_world(html)
            finally:
                enrich_mod._RW_FN = orig
            self.assertEqual(nat, py)

        @settings(max_examples=50)
        @given(
            title=st.sampled_from([
                "MorphMPC: Differentiable Contact MPC",
                "Toccata: Tactile Control",
                "Short Hops Long Plans",
                "Unrelated Cooking Guide",
                "A Very Long Paper Title With Almost Nothing Matching",
                "PI05: Vision-Language-Action",
            ]),
            notes=st.lists(
                st.sampled_from(["morphmpc", "toccata", "shorthops", "pi05", "samplerreplay", "xyz"]),
                min_size=1,
                max_size=5,
                unique=True,
            ),
        )
        def test_prop_native_equals_pure_python_title_matches_note(self, title: str, notes: list[str]):
            existing = {k: f"/tmp/{k}.md" for k in notes}
            daemon_mod._NOTES_MATCH_CACHE = None
            nat = daemon_mod.title_matches_note(title, existing)
            orig_lib, orig_fn = daemon_mod._LIB, daemon_mod._HALF_FN
            try:
                daemon_mod._LIB = daemon_mod._HALF_FN = None
                daemon_mod._NOTES_MATCH_CACHE = None
                py = daemon_mod.title_matches_note(title, existing)
            finally:
                daemon_mod._LIB, daemon_mod._HALF_FN = orig_lib, orig_fn
                daemon_mod._NOTES_MATCH_CACHE = None
            self.assertEqual(nat, py)
else:
    class PropertyRegressionTests(unittest.TestCase):
        @unittest.skip("hypothesis is not installed")
        def test_hypothesis_suite(self):
            pass


if __name__ == "__main__":
    unittest.main()
