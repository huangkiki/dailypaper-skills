#!/usr/bin/env python3
"""Batch-enrich arXiv papers from HTML/abs/PDF pages (C accelerated + pure-Python fallback)."""
from __future__ import annotations

import asyncio, ctypes, json, re, sys, threading
from collections import Counter
from pathlib import Path

_DIR = Path(__file__).resolve().parent
for _p in (str(_DIR.parent / "_shared"), str(_DIR)):
    if _p not in sys.path: sys.path.insert(0, _p)

from extract_affiliations import extract_affiliations as parse_pdf_affiliations, has_inst_keyword
from user_config import build_ac, extract_arxiv_id, load_fastcore, temp_file_path, write_json_out

SEMAPHORE_LIMIT, CURL_TIMEOUT = 10, 30
METHOD_STOP = frozenset((
    "Abstract Introduction Method Methods Methodology Results Conclusion Conclusions Discussion Experiments Experiment "
    "Evaluation Background Appendix Supplementary References Related Overview Preliminaries Framework Acknowledgements "
    "Acknowledgments CVPR ICCV ECCV NeurIPS ICML ICLR IEEE AAAI IJCAI SIGCHI SIGGRAPH ICRA IROS CoRL RSS WACV BMVC ACCV "
    "MICCAI ACL EMNLP NAACL RGB GPU CPU TPU CNN MLP SGD ADAM GAN RNN LSTM GRU API URL HTML PDF JSON XML FPS IoU MAP FID "
    "PSNR SSIM LPIPS MSE MAE BCE CE KL GNN VAE ELBO EM SoTA SOTA TODO NOTE TBD Table Figure Section Eq Equation Algorithm "
    "Step Phase Stage Layer Block Module Head Loss Input Output Data Model Network Training Testing Inference Baseline "
    "Ablation II III IV VI VII VIII IX XI XII LaTeX BibTeX ArXiv"
).split())
REAL_WORLD_KEYWORDS = (
    "real robot", "real-world experiment", "physical robot", "real world evaluation", "hardware experiment",
    "deployed on", "real-world deployment", "real manipulation", "physical experiment", "real-world result",
    "real-world task", "real-world environment",
)
_LIB = load_fastcore()
_RW_AC = build_ac(_LIB, [k.encode("ascii") for k in REAL_WORLD_KEYWORDS]) if _LIB is not None else None
_RW_FN, _TOK_FN, _TLS = (_LIB.ac_has_any if _RW_AC else None), (_LIB.html_top_method_tokens if _LIB else None), threading.local()

_REAL_WORLD_RE = re.compile("|".join(re.escape(k) for k in REAL_WORLD_KEYWORDS), re.IGNORECASE)
_TAG_RE, _WS_RE = re.compile(r"<[^>]+>"), re.compile(r"\s+")
_IMG_SRC_RE = re.compile(r'<img\b[^>]+src=["\']([^"\'>]+)["\']', re.IGNORECASE)
_VER_PREFIX_RE, _SKIP_FIG_WORDS = re.compile(r"\d{4}\.\d{4,5}v\d+/"), ("icon", "logo", "badge", "inline", "orcid", "creative")
_PERSON_RE = re.compile(r'class="ltx_personname"[^>]*>(.*?)</span>', re.DOTALL)
_AFFIL_CLS_RE = re.compile(r'class="[^"]*(?:ltx_role_affil|ltx_contact)[^"]*"[^>]*>(.*?)</(?:span|div|p|td)', re.DOTALL)
_METHOD_TOKEN_RE = re.compile(r"\b(?:[A-Z][a-z]+(?:[A-Z][a-z]*)+(?:V?\d+|[a-z]?)?|[A-Z]{2,}(?:[-_]\d+)?|[A-Z][a-z]+-[A-Z][a-z]+(?:-[A-Z][a-z]+)?)\b")
_WORD_ALPHA_RE, _CITE_RE = re.compile(r"\b[A-Za-z]+\b"), re.compile(r"\s*\[\d+(?:,\s*\d+)*\]")
_ABS_AUTHOR_RE = re.compile(r'<meta\s+name="citation_author"\s+content="([^"]+)"')
_ABS_AFFIL_RE = re.compile(r'<meta\s+name="citation_author_institution"\s+content="([^"]+)"')


def strip_tags(html: str) -> str: return _TAG_RE.sub("", html) if "<" in html else html
def _hdr_region(html: str) -> tuple[str, int]:
    p = html.find("ltx_abstract")
    return html[:p if p > 0 else min(len(html), 80000)], p


def _iter_headers(html: str):
    pos, n = 0, len(html)
    i1 = html.find("<h2", 0); i2 = html.find("<h3", 0, i1 if i1 >= 0 else n)
    while i1 >= 0 or i2 >= 0:
        use1 = i1 >= 0 and (i2 < 0 or i1 < i2)
        start, close = (i1, "</h2>") if use1 else (i2, "</h3>")
        gt = html.find(">", start); end = html.find(close, gt + 1) if gt >= 0 else -1
        if end < 0: break
        pos = end + 5; yield start, gt + 1, end, pos
        if use1:
            i1 = html.find("<h2", pos)
            if i2 < 0: i2 = html.find("<h3", pos, i1 if i1 >= 0 else n)
        else: i2 = html.find("<h3", pos, i1 if i1 >= 0 else n)


async def _run_sub(args: tuple[str, ...], timeout: int, stdin_b: bytes | None = None) -> bytes:
    proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE if stdin_b is not None else None, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await asyncio.wait_for(proc.communicate(stdin_b), timeout=timeout)
    return out


async def curl_fetch(url: str, sem: asyncio.Semaphore, timeout: int = CURL_TIMEOUT, retries: int = 3) -> str:
    for attempt in range(1, retries + 1):
        async with sem:
            try:
                if out := await _run_sub(("curl", "-sL", "--max-time", str(timeout), url), timeout + 5): return out.decode("utf-8", errors="replace")
            except Exception as e: print(f"  [curl] attempt {attempt}/{retries} failed {url}: {e}", file=sys.stderr)
        if attempt < retries: await asyncio.sleep(3 * attempt)
    return ""


def extract_figure_url(html: str, arxiv_id: str) -> str:
    pos = 0
    while (start := html.find("<figure", pos)) >= 0 and (end := html.find("</figure>", start)) >= 0:
        pos = end + 9
        if not (im := _IMG_SRC_RE.search(html, start, end)): continue
        url = im.group(1).strip(); low = url.lower()
        if not url or low.startswith(("data:", "javascript:")) or any(w in low for w in _SKIP_FIG_WORDS): continue
        if url.startswith("/"): return "https://arxiv.org" + url
        if not low.startswith(("http://", "https://")):
            return ("https://arxiv.org/html/" + url) if _VER_PREFIX_RE.match(url) else f"https://arxiv.org/html/{arxiv_id}/{url}"
        return url
    return ""


def extract_authors_html(html: str) -> list[str]:
    region, _ = _hdr_region(html)
    return [n for m in _PERSON_RE.finditer(region) if (n := strip_tags(m.group(1)).strip()) and len(n) < 80 and not any(k in n.lower() for k in ("university", "institute", "department"))]


def extract_affiliations_html(html: str) -> list[str]:
    region, abs_pos = _hdr_region(html)
    affils = {t for m in _AFFIL_CLS_RE.finditer(region) if 3 < len(t := strip_tags(m.group(1)).strip(" ,;.")) < 500}
    if (art := html.find("<article")) >= 0 and abs_pos > art:
        for line in strip_tags(html[art:abs_pos]).split("\n"):
            if 5 <= len(s := line.strip()) <= 500 and has_inst_keyword(s): affils.add(s.strip(" ,;."))
    return list(affils)


def extract_section_headers(html: str) -> list[str]:
    out = []
    for _, inner_s, inner_e, _ in _iter_headers(html):
        t = strip_tags(html[inner_s:inner_e]).strip().lstrip("0123456789.").lstrip()
        if t and len(t) < 200:
            out.append(t)
            if len(out) >= 25: break
    return out


def extract_captions(html: str) -> list[str]:
    out, pos = [], 0
    while len(out) < 8 and (idx := html.find("caption", pos)) >= 0:
        if idx >= 4 and html[idx - 4:idx] == "<fig": close, clen = "</figcaption>", 13
        elif idx >= 1 and html[idx - 1] == "<": close, clen = "</caption>", 10
        else: pos = idx + 7; continue
        gt = html.find(">", idx + 7); end = html.find(close, gt + 1) if gt >= 0 else -1
        if end < 0: break
        pos = end + clen
        if 10 <= len(t := _WS_RE.sub(" ", strip_tags(html[gt + 1:end]).strip())) <= 200: out.append(t)
    return out


def extract_has_real_world(html: str) -> bool:
    if _RW_FN is not None:
        b = html.encode("ascii") if html.isascii() else html.encode("utf-8")
        return bool(_RW_FN(_RW_AC, b, len(b)))
    return _REAL_WORLD_RE.search(html) is not None


def extract_method_names(html: str, paper_title: str) -> list[str]:
    stop = METHOD_STOP | {w for w in _WORD_ALPHA_RE.findall(paper_title) if len(w) >= 3}
    if _TOK_FN is not None:
        buf = getattr(_TLS, "buf", None)
        if buf is None: buf = _TLS.buf = ctypes.create_string_buffer(4096)
        b = html.encode("ascii") if html.isascii() else html.encode("utf-8")
        n = _TOK_FN(b, len(b), buf, 4096)
        cands = buf.raw[:n].decode("ascii", "ignore").splitlines()
    else:
        cands = [n for n, c in Counter(_METHOD_TOKEN_RE.findall(strip_tags(html))).most_common(40) if c >= 2]
    out, seen = [], set()
    for name in cands:
        if len(name) >= 2 and name not in stop and (low := name.lower()) not in seen:
            seen.add(low); out.append(name)
            if len(out) >= 20: break
    return out


def extract_method_summary(html: str) -> str:
    intro_span: tuple[int, int] | None = None; sec = ""; prev: tuple[int, str] | None = None
    for start, inner_s, inner_e, pos in _iter_headers(html):
        if prev is not None:
            if prev[1] == "m": sec = strip_tags(html[prev[0]:start]); break
            if intro_span is None: intro_span = (prev[0], start)
            prev = None
        ht = strip_tags(html[inner_s:inner_e]).lower()
        if any(k in ht for k in ("method", "approach", "framework", "proposed")): prev = (pos, "m")
        elif intro_span is None and "introduction" in ht: prev = (pos, "i")
    if not sec and prev is not None:
        if prev[1] == "m": sec = strip_tags(html[prev[0]:])
        elif intro_span is None: intro_span = (prev[0], len(html))
    if not sec and intro_span is not None:
        sec = "\n".join([p.strip() for p in strip_tags(html[intro_span[0]:intro_span[1]]).split("\n\n") if p.strip()][-2:])
    if not sec: return ""
    sec = _CITE_RE.sub("", _WS_RE.sub(" ", sec).strip())
    if len(sec) > 500:
        end = sec.rfind(". ", 300, 550)
        sec = sec[:end + 1] if end > 0 else sec[:500].rsplit(" ", 1)[0] + "..."
    return sec if len(sec) >= 100 else ""


def extract_from_abs(html: str) -> dict:
    return {"authors": [a.strip() for a in _ABS_AUTHOR_RE.findall(html) if a.strip()],
            "affiliations": list({m.strip() for m in _ABS_AFFIL_RE.findall(html) if m.strip()})}


async def extract_affiliations_pdf(arxiv_id: str, sem: asyncio.Semaphore, retries: int = 3) -> list[str]:
    for attempt in range(1, retries + 1):
        async with sem:
            try:
                if pdf_b := await _run_sub(("curl", "-sL", "--max-time", str(CURL_TIMEOUT), f"https://arxiv.org/pdf/{arxiv_id}"), CURL_TIMEOUT + 5):
                    if (txt_b := await _run_sub(("pdftotext", "-l", "2", "-", "-"), 15, pdf_b)) and (affs := parse_pdf_affiliations(txt_b.decode("utf-8", errors="replace"))):
                        return affs
            except Exception as e: print(f"  [pdf] attempt {attempt}/{retries} failed {arxiv_id}: {e}", file=sys.stderr)
        if attempt < retries: await asyncio.sleep(3 * attempt)
    return []


async def enrich_one(paper: dict, sem: asyncio.Semaphore) -> dict:
    if not (aid := paper.get("arxiv_id") or extract_arxiv_id(paper.get("url", ""))): return paper
    res = dict(paper)
    try:
        html = await curl_fetch(f"https://arxiv.org/html/{aid}", sem)
        ha, hf, fig, hdrs, caps, rw, mnames, msum = [], [], "", [], [], False, [], ""
        if len(html) > 1000:
            fig, ha, hf = extract_figure_url(html, aid), extract_authors_html(html), extract_affiliations_html(html)
            hdrs, caps, rw = extract_section_headers(html), extract_captions(html), extract_has_real_world(html)
            mnames, msum = extract_method_names(html, paper.get("title", "")), extract_method_summary(html)
        aa, af = [], []
        if (not ha or not hf) and (abs_html := await curl_fetch(f"https://arxiv.org/abs/{aid}", sem)):
            ad = extract_from_abs(abs_html); aa, af = ad["authors"], ad["affiliations"]
        pf = await extract_affiliations_pdf(aid, sem) if not (hf or af) else []
        res["figure_url"] = fig or paper.get("figure_url", "")
        if chosen := (hf or af or pf): res["affiliations"] = ", ".join(chosen)
        if chosen := (ha or aa): res["authors"] = ", ".join(chosen)
        res.update(section_headers=hdrs, captions=caps, has_real_world=rw, method_names=mnames, method_summary=msum)
    except Exception as e: print(f"  [error] {aid}: {e}", file=sys.stderr)
    return res


async def enrich_all(papers: list[dict]) -> list[dict]:
    sem = asyncio.Semaphore(SEMAPHORE_LIMIT)
    return [papers[i] if isinstance(r, Exception) else r for i, r in enumerate(await asyncio.gather(*(enrich_one(p, sem) for p in papers), return_exceptions=True))]


def main() -> None:
    inp = sys.argv[1] if len(sys.argv) >= 2 and sys.argv[1].endswith(".json") else None
    outp = sys.argv[2] if len(sys.argv) >= 3 and sys.argv[2].endswith(".json") else (sys.argv[1] if len(sys.argv) >= 2 and not inp else None)
    if not inp and (auto := temp_file_path("daily_papers_top30.json")).exists(): inp = str(auto)
    try: raw = Path(inp).read_text(encoding="utf-8", errors="replace") if inp else sys.stdin.read()
    except FileNotFoundError: write_json_out([], outp); sys.exit(1)
    if not raw.strip(): write_json_out([], outp); return
    try: papers = json.loads(raw)
    except json.JSONDecodeError: write_json_out([], outp); sys.exit(1)
    write_json_out(asyncio.run(enrich_all(papers)) if papers else [], outp or (str(temp_file_path("daily_papers_enriched.json")) if papers else None))


if __name__ == "__main__":
    main()
