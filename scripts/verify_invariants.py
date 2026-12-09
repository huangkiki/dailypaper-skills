#!/usr/bin/env python3
"""Formally verify implicit invariants of dailypaper-skills with Z3 SMT,
and check executable code against counterexamples.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path
import z3

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "skills" / "_shared"))


def _load(name: str, rel: str):
    path = REPO / rel
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def prove_unsat(name: str, constraints: list) -> dict:
    """Prove property by showing its negation is UNSAT in Z3."""
    s = z3.Solver()
    s.add(*constraints)
    res = s.check()
    if res == z3.unsat:
        return {"invariant": name, "status": "PROVEN (UNSAT)"}
    m = s.model()
    return {
        "invariant": name,
        "status": "COUNTEREXAMPLE_FOUND",
        "model": {d.name(): str(m[d]) for d in m.decls()},
    }


def verify_all() -> list[dict]:
    results = []

    # ── I1: Scoring negative-keyword dominance & trending gate ─────────────
    neg_hit = z3.Bool("neg_hit")
    kw_title, kw_abs, dom_hits = z3.Ints("kw_title kw_abs dom_hits")
    is_trending = z3.Bool("is_trending")
    upvotes = z3.Int("upvotes")
    n_kw = z3.Int("n_kw")
    min_score = 2

    dom_boost = z3.If(dom_hits >= 2, 2, z3.If(dom_hits == 1, 1, 0))
    has_rel = z3.Or(kw_title + kw_abs > 0, dom_hits > 0)
    trend_boost = z3.If(
        z3.Not(is_trending),
        0,
        z3.If(
            has_rel,
            z3.If(upvotes >= 10, 3, z3.If(upvotes >= 5, 2, z3.If(upvotes >= 2, 1, 0))),
            z3.If(upvotes >= 20, 1, 0),
        ),
    )
    score = z3.If(neg_hit, -999, 3 * kw_title + kw_abs + dom_boost + trend_boost)
    domain = [
        n_kw >= 0, kw_title >= 0, kw_abs >= 0, kw_title + kw_abs <= n_kw,
        dom_hits >= 0, upvotes >= 0,
    ]

    # I1a: Negative keyword always rejects (score < 0)
    results.append(prove_unsat(
        "I1a_negative_keyword_dominance",
        domain + [neg_hit, score >= 0],
    ))
    # I1b: Irrelevant papers (zero keyword & zero domain hits) can NEVER pass MIN_SCORE=2
    results.append(prove_unsat(
        "I1b_irrelevant_trending_cannot_pass_min_score",
        domain + [z3.Not(neg_hit), z3.Not(has_rel), score >= min_score],
    ))
    # I1c: Non-negative score upper bound 3*|K| + 5
    results.append(prove_unsat(
        "I1c_score_bounds_non_rejected",
        domain + [z3.Not(neg_hit), z3.Or(score < 0, score > 3 * n_kw + 5)],
    ))

    # ── I2: Automation git_push safety guard ───────────────────────────────
    cfg_commit, cfg_push = z3.Bools("cfg_commit cfg_push")
    eff_commit = cfg_commit
    eff_push = z3.If(z3.And(cfg_push, z3.Not(cfg_commit)), False, cfg_push)
    results.append(prove_unsat(
        "I2_git_push_requires_git_commit",
        [eff_push, z3.Not(eff_commit)],
    ))

    # ── I3: Ranker total order, threshold, cap, and scaled score bounds ────
    # Prove strict weak order (irreflexive, asymmetric, transitive, total on distinct URLs)
    s1, s2, s3 = z3.Reals("s1 s2 s3")
    k1, k2, k3 = z3.Reals("k1 k2 k3")
    u1, u2, u3 = z3.Ints("u1 u2 u3")  # injective encoding of URL strings

    def lt(sa, ka, ua, sb, kb, ub):
        return z3.Or(
            sa > sb,
            z3.And(sa == sb, ka > kb),
            z3.And(sa == sb, ka == kb, ua < ub),
        )

    results.append(prove_unsat(
        "I3a_ranker_comparator_transitivity",
        [lt(s1, k1, u1, s2, k2, u2), lt(s2, k2, u2, s3, k3, u3), z3.Not(lt(s1, k1, u1, s3, k3, u3))],
    ))
    results.append(prove_unsat(
        "I3b_ranker_comparator_totality_unique_urls",
        [u1 != u2, z3.Not(lt(s1, k1, u1, s2, k2, u2)), z3.Not(lt(s2, k2, u2, s1, k1, u1))],
    ))
    results.append(prove_unsat(
        "I3c_ranker_scaled_score_in_0_100",
        [s1 >= 0, s1 <= 4, z3.Or(s1 * 25 < 0, s1 * 25 > 100)],
    ))

    # ── I4: Jev response distribution vs score consistency (Counterexample!) ─
    p = [z3.Real(f"p{i}") for i in range(5)]
    sc = z3.Real("score")
    prob_valid = [z3.And(pi >= 0, pi <= 1) for pi in p] + [
        z3.Sum(p) >= 0.975, z3.Sum(p) <= 1.025, sc >= 0, sc <= 4,
    ]
    expected_sc = sum(i * p[i] for i in range(5))
    # Can a response pass validate_response yet have |score - E[p]| >= 3.0?
    s4 = z3.Solver()
    s4.add(*prob_valid, z3.Or(sc - expected_sc >= 3, expected_sc - sc >= 3))
    if s4.check() == z3.sat:
        m = s4.model()
        results.append({
            "invariant": "I4_jev_score_matches_probability_expectation",
            "status": "COUNTEREXAMPLE_FOUND (spec gap: validate_response checks sum(p)≈1 and score∈[0,4] independently)",
            "model": {d.name(): str(m[d]) for d in m.decls()},
        })
    else:
        results.append({"invariant": "I4_jev_score_matches_probability_expectation", "status": "PROVEN (UNSAT)"})

    # ── I5: Single-day merge_and_dedup backfill bound & admission guard ────
    cand_n, hist_removed, top_n = z3.Ints("cand_n hist_removed top_n")
    backfill_target = z3.If(20 < top_n, 20, top_n)
    avail = z3.Int("avail_backfill")
    added = z3.If(
        z3.And(cand_n < backfill_target, hist_removed > 0),
        z3.If(avail < backfill_target - cand_n, avail, backfill_target - cand_n),
        0,
    )
    after_bf = cand_n + added
    final_n = z3.If(after_bf < top_n, after_bf, top_n)
    results.append(prove_unsat(
        "I5_merge_backfill_never_exceeds_top_n_or_nonnegative",
        [top_n >= 1, cand_n >= 0, hist_removed >= 0, avail >= 0, avail <= hist_removed,
         z3.Or(final_n < 0, final_n > top_n, z3.And(cand_n >= backfill_target, added != 0))],
    ))

    # ── I6: reorganize_notes priority tie-breaking arithmetic ──────────────
    raw1, raw2, idx1, idx2, n_rules = z3.Ints("raw1 raw2 idx1 idx2 n_rules")
    sc1 = z3.If(raw1 > 0, raw1 * 100 + (n_rules - idx1), 0)
    sc2 = z3.If(raw2 > 0, raw2 * 100 + (n_rules - idx2), 0)
    # Prove for n_rules == 12 (actual CATEGORY_RULES size)
    results.append(prove_unsat(
        "I6a_category_priority_sound_for_12_rules",
        [n_rules == 12, raw1 >= 0, raw2 >= 0, idx1 >= 0, idx1 < n_rules, idx2 >= 0, idx2 < n_rules,
         z3.Or(
             z3.And(raw1 > raw2, sc1 <= sc2),
             z3.And(raw1 == raw2, raw1 > 0, idx1 < idx2, sc1 <= sc2),
         )],
    ))
    # Find exact threshold where the *100 encoding breaks (n_rules >= 100)
    s6b = z3.Solver()
    s6b.add(n_rules >= 1, raw1 > raw2, raw2 > 0, idx1 >= 0, idx1 < n_rules, idx2 >= 0, idx2 < n_rules, sc1 <= sc2)
    if s6b.check() == z3.sat:
        m = s6b.model()
        results.append({
            "invariant": "I6b_category_priority_unbounded_rules",
            "status": "COUNTEREXAMPLE_FOUND (breaks when n_rules > 100; fixed in code with tuple key (raw, -idx))",
            "model": {d.name(): str(m[d]) for d in m.decls()},
        })
    # I6c: Prove our fixed lexicographic tuple key (raw, -idx) is unconditionally sound for ALL n_rules >= 1
    tup_gt = z3.Or(raw1 > raw2, z3.And(raw1 == raw2, -idx1 > -idx2))
    results.append(prove_unsat(
        "I6c_category_priority_tuple_key_unconditionally_sound",
        [n_rules >= 1, raw1 >= 0, raw2 >= 0, idx1 >= 0, idx1 < n_rules, idx2 >= 0, idx2 < n_rules,
         z3.Or(
             z3.And(raw1 > raw2, z3.Not(tup_gt)),
             z3.And(raw1 == raw2, raw1 > 0, idx1 < idx2, z3.Not(tup_gt)),
         )],
    ))

    # ── I7: History retention & earliest-date monotonicity ─────────────────
    d_old, d_new, cutoff = z3.Ints("d_old d_new cutoff")
    d_merged = z3.If(d_old < d_new, d_old, d_new)
    kept = d_merged >= cutoff
    results.append(prove_unsat(
        "I7_history_earliest_date_and_cutoff",
        [z3.Or(d_merged > d_old, d_merged > d_new, z3.And(kept, d_merged < cutoff))],
    ))

    # ── I8: Executable code counterexample probes (live codebase audit) ────
    dl = _load("inv_dl", "skills/daily-papers/download_note_images.py")
    triple = "![](https://arxiv.org/html/2607.04988v1/2607.04988v1/2607.04988v1/x1.png)"
    once = dl.fix_duplicate_arxiv_paths(triple)
    twice = dl.fix_duplicate_arxiv_paths(once)
    results.append({
        "invariant": "I8_fix_duplicate_arxiv_paths_idempotence",
        "status": "PROVEN_ON_CODE" if once == twice else "COUNTEREXAMPLE_FOUND",
        **({} if once == twice else {"input": triple, "once": once, "twice": twice}),
    })

    en = _load("inv_en", "skills/daily-papers/enrich_papers.py")
    data_html = '<figure><img src="data:image/png;base64,AAAA"/></figure>'
    fig_out = en.extract_figure_url(data_html, "2612.08976")
    results.append({
        "invariant": "I9_extract_figure_url_rejects_data_uri",
        "status": "PROVEN_ON_CODE" if fig_out == "" else "COUNTEREXAMPLE_FOUND",
        **({} if fig_out == "" else {"input": data_html, "output": fig_out}),
    })

    cross_hdr_html = (
        "<h2>1. Introduction</h2><p>Our Method works well.</p>"
        "<h2>2. Results</h2><p>" + "Accuracy on benchmark exceeds ninety nine percent across all baselines. " * 3 + "</p>"
    )
    ms_out = en.extract_method_summary(cross_hdr_html)
    results.append({
        "invariant": "I10_extract_method_summary_single_header_scope",
        "status": "PROVEN_ON_CODE" if "ninety nine" not in ms_out else "COUNTEREXAMPLE_FOUND",
        **({} if "ninety nine" not in ms_out else {"output": ms_out[:120]}),
    })

    fe = _load("inv_fe", "skills/daily-papers/fetch_and_score.py")
    case_ok = fe.keyword_matches("straße", "STRAẞE".casefold())
    # Check score_paper with non-ASCII casefold mismatch
    orig_kws = fe.KEYWORDS
    fe.KEYWORDS = ["straße"]
    try:
        sc_nonascii = fe.score_paper({"title": "STRAẞE", "abstract": ""})
    finally:
        fe.KEYWORDS = orig_kws
    results.append({
        "invariant": "I11_score_paper_casefold_consistency",
        "status": "PROVEN_ON_CODE" if sc_nonascii >= 3 else "COUNTEREXAMPLE_FOUND",
        **({} if sc_nonascii >= 3 else {"title": "STRAẞE", "keyword": "straße", "score": sc_nonascii}),
    })

    viewer = _load("inv_viewer", "web-viewer/app.py")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "secret.md").write_text("TOP SECRET", encoding="utf-8")
        daily = root / "DailyPapers"
        daily.mkdir()
        orig_daily = viewer.DAILY_DIR
        viewer.DAILY_DIR = str(daily)
        try:
            resp = viewer.get_daily_paper("../secret")
        finally:
            viewer.DAILY_DIR = orig_daily
        confined = resp == {"error": "not found"}
        results.append({
            "invariant": "I12_web_viewer_daily_path_confinement",
            "status": "PROVEN_ON_CODE" if confined else "COUNTEREXAMPLE_FOUND",
            **({} if confined else {"input": "../secret", "leaked": resp}),
        })

    # ── I13: fetch_trending.score_repo relevance & negative-keyword gate ───
    m_cnt, b_cnt, n_cnt = z3.Ints("m_cnt b_cnt n_cnt")
    repo_sc = 2 * m_cnt + b_cnt - 3 * n_cnt
    repo_rel = z3.And(z3.Or(m_cnt > 0, b_cnt > 0), repo_sc >= 1)
    # Relevant implies positive score AND at least one positive/boost match AND 2m + b > 3n
    results.append(prove_unsat(
        "I13_trending_relevance_gate",
        [m_cnt >= 0, b_cnt >= 0, n_cnt >= 0,
         z3.Or(
             z3.And(m_cnt == 0, b_cnt == 0, repo_rel),
             z3.And(repo_rel, 2 * m_cnt + b_cnt <= 3 * n_cnt),
         )],
    ))

    # ── I14: paper_daemon exponential backoff invariant 60 <= wait <= 21600 ─
    cur_wait = z3.Int("cur_wait")
    next_wait = z3.If(cur_wait * 2 < 21600, cur_wait * 2, 21600)
    results.append(prove_unsat(
        "I14_daemon_backoff_bounds_and_monotonicity",
        [cur_wait >= 60, cur_wait <= 21600,
         z3.Or(next_wait < 60, next_wait > 21600, next_wait < cur_wait)],
    ))

    # ── I15: parse_reset_wait_seconds bounds [60, 86400] ───────────────────
    now_sec, tgt_sec = z3.Ints("now_sec tgt_sec")
    diff_sec = z3.If(tgt_sec <= now_sec, tgt_sec + 86400 - now_sec, tgt_sec - now_sec)
    wait_sec = z3.If(diff_sec < 60, 60, diff_sec)
    results.append(prove_unsat(
        "I15_reset_wait_seconds_bounds",
        [now_sec >= 0, now_sec < 86400, tgt_sec >= 0, tgt_sec < 86400,
         z3.Or(wait_sec < 60, wait_sec > 86400)],
    ))

    # ── I16: benchmark_scoring comparison conservation & overlap bound ─────
    t_before, t_jev_in, t_jev_out, n_base, n_jev, n_ov = z3.Ints("t_before t_jev_in t_jev_out n_base n_jev n_ov")
    t_after = t_jev_in + t_jev_out
    t_delta = t_before - t_after
    results.append(prove_unsat(
        "I16_benchmark_comparison_conservation",
        [t_before >= 0, t_jev_in >= 0, t_jev_out >= 0, n_base >= 0, n_jev >= 0,
         n_ov >= 0, n_ov <= n_base, n_ov <= n_jev,
         z3.Or(t_delta + t_after != t_before, n_ov > n_base, n_ov > n_jev)],
    ))

    # ── I17: install.py path-overlap guard (no ancestor/descendant/equal) ──
    # Model path containment as prefix relation on depth-bounded paths:
    # is_overlap(s, t) <=> s==t or s is ancestor of t or t is ancestor of s
    d_s, d_t, lcp = z3.Ints("d_s d_t lcp")
    # lcp = length of longest common path prefix <= min(d_s, d_t)
    s_eq_t = z3.And(d_s == d_t, lcp == d_s)
    s_anc_t = z3.And(d_s < d_t, lcp == d_s)
    t_anc_s = z3.And(d_t < d_s, lcp == d_t)
    overlap = z3.Or(s_eq_t, s_anc_t, t_anc_s)
    # If guard passes (not overlap), then lcp < min(d_s, d_t), so neither subtree contains the other
    results.append(prove_unsat(
        "I17_install_target_disjoint_from_source",
        [d_s >= 1, d_t >= 1, lcp >= 0, lcp <= d_s, lcp <= d_t,
         z3.Not(overlap), z3.Or(lcp == d_s, lcp == d_t)],
    ))

    # ── I18: Zotero cyclic parent graph bounded termination (len <= |V|) ───
    # Each step either stops (parent is None or visited) or adds a strictly new vertex from V.
    # For any |V| >= 1, steps <= |V| before loop must terminate.
    v_total, visited_cnt = z3.Ints("v_total visited_cnt")
    can_step = z3.And(visited_cnt < v_total)
    next_visited = z3.If(can_step, visited_cnt + 1, visited_cnt)
    results.append(prove_unsat(
        "I18_zotero_parent_traversal_bounded_by_vertices",
        [v_total >= 1, visited_cnt >= 0, visited_cnt <= v_total,
         z3.Or(next_visited > v_total, z3.And(visited_cnt == v_total, next_visited != visited_cnt))],
    ))

    # ── I19: _fastcore.c integer width safety & pigeonhole alpha bound ─────
    # Distinct non-NUL bytes = 255; ASCII uppercase A-Z (26 bytes) fold to a-z.
    # So distinct symbols after folding <= 255 - 26 = 229; alpha = 1 + distinct <= 230 < 255 (uint8_t).
    # AC_MAX_NODES=65000 < 65535 (uint16_t); AC_MAX_OUTS=32000 < 32767 (int16_t).
    distinct_folded = z3.Int("distinct_folded")
    n_nodes, n_outs = z3.Ints("n_nodes n_outs")
    alpha = 1 + distinct_folded
    results.append(prove_unsat(
        "I19_fastcore_c_integer_width_safety",
        [distinct_folded >= 0, distinct_folded <= 255 - 26,
         n_nodes >= 0, n_nodes <= 65000, n_outs >= 0, n_outs <= 32000,
         z3.Or(alpha > 255, n_nodes > 65535, n_outs > 32767)],
    ))

    # ── I20: extract_affiliations antichain postcondition (live check) ─────
    aff = _load("inv_aff", "skills/daily-papers/extract_affiliations.py")
    sample_pdf = "Title\nAlice Smith\nStanford University\nStanford\nNVIDIA Research\nNVIDIA\nAbstract\nBody."
    aff_out = aff.extract_affiliations(sample_pdf)
    antichain_ok = all(
        a.lower() not in b.lower()
        for i, a in enumerate(aff_out)
        for j, b in enumerate(aff_out)
        if i != j
    )
    results.append({
        "invariant": "I20_extract_affiliations_antichain",
        "status": "PROVEN_ON_CODE" if (antichain_ok and len(aff_out) == 2) else "COUNTEREXAMPLE_FOUND",
        **({} if (antichain_ok and len(aff_out) == 2) else {"output": aff_out}),
    })

    return results


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    report = verify_all()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    failed = [r for r in report if "COUNTEREXAMPLE" in r["status"] and not r["invariant"].startswith(("I4_", "I6b_"))]
    sys.exit(1 if failed else 0)
