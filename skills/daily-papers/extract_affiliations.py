#!/usr/bin/env python3
"""Extract affiliations from PDF header text (single-call C Aho-Corasick + Python fallback)."""
from __future__ import annotations

import ctypes, json, re, sys, threading
from pathlib import Path

_SHARED = Path(__file__).resolve().parent.parent / "_shared"
if str(_SHARED) not in sys.path: sys.path.insert(0, str(_SHARED))
from user_config import build_ac, load_fastcore

INST_KEYWORDS = [
    "university", "universite", "università", "universität", "institute", "laboratory", "college",
    "school of", "center for", "centre for", "academy", "polytechnic", "department of", "faculty of",
    "research center", "research centre", "national lab", "google", "nvidia", "meta ai", "meta platforms",
    "microsoft", "deepmind", "openai", "alibaba", "tencent", "baidu", "bytedance", "amazon", "apple",
    "samsung", "huawei", "intel", "qualcomm", "adobe", "salesforce", "ibm research", "uber", "waymo",
    "toyota", "sony", "bosch", "damo academy", "mit ", "csail", "stanford", "berkeley", "cmu", "caltech",
    "eth zurich", "eth zürich", "epfl", "kaist", "inria", "mpi ", "fair ", "max planck", "cnrs",
    "tsinghua", "peking", "westlake", "hkust", "hku ", "fudan", "sjtu", "zju", "nju", "ustc", "cuhk",
    "shanghaitech", "chinese academy", "shanghai ai", "nanjing university", "nankai", "south china",
]
_BND_SET = {"intel", "nju", "uber", "fair "}
_SUB_KWS = tuple(k for k in INST_KEYWORDS if k not in _BND_SET)
_NON_ASCII_KWS = tuple(k for k in INST_KEYWORDS if not k.isascii())
_BND_RE = re.compile(r"\b(?:intel|nju|uber|fair)\b")

_LIB, _TLS = load_fastcore(), threading.local()
_INST_AC = build_ac(_LIB, [k.strip().encode("ascii") if k in _BND_SET else k.encode("ascii") for k in INST_KEYWORDS if k.isascii()],
                    wbs=[1 if k in _BND_SET else 0 for k in INST_KEYWORDS if k.isascii()]) if _LIB is not None else None
_AC_HAS_ANY, _AC_FIND_LINES = (_LIB.ac_has_any if _INST_AC else None), (_LIB.ac_find_matching_lines if _INST_AC else None)

_HEADER_STOP_RE = re.compile(r"^(?:a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|1[\s.]+(?:introduction|related work)|i\.\s+introduction|introduction|summary|overview)\b", re.IGNORECASE)
_SENT_W1 = frozenset("we our this to for however although moreover furthermore specifically enabling by which that these recent current existing proposed novel a an has have can also experiments results demonstrate address propose introduce present".split())
_SENT_W2 = frozenset(("in this", "based on", "show that"))
_NOISE_PREFIX = ("http://", "https://", "mailto:", "arxiv:", "keywords", "preprint", "under review", "published", "accepted", "submitted", "proceedings", "project", "code:", "model:", "correspondence", "equal contribution", "project lead", "corresponding author")
_ARXIV_START_RE, _DIGIT_RE = re.compile(r"^\d{4}\.\d{4,5}"), re.compile(r"\d")
_CIT_RE, _ALPHA_RE = re.compile(r"\([A-Z][a-z]+ et al\.|et al\.\s*[,;]?\s*\d{4}"), re.compile(r"[A-Za-z]+")
_SPLIT_C_RE, _SPLIT_S_RE = re.compile(r",\s*(?=\d+\s+[A-Z])"), re.compile(r"\s+(?=\d+\s+[A-Z])")
_COPYRIGHT_RE = re.compile(r"©\s*\d{4}\s+(.+?)(?:\.|$)", re.MULTILINE)


def has_inst_keyword(line: str) -> bool:
    if _AC_HAS_ANY is not None:
        if not line.isascii() and any(k in line.lower() for k in _NON_ASCII_KWS): return True
        b = line.encode("ascii") if line.isascii() else line.encode("utf-8")
        return bool(_AC_HAS_ANY(_INST_AC, b, len(b)))
    low = line.lower()
    return any(k in low for k in _SUB_KWS) or (_BND_RE.search(low) is not None)


def looks_like_sentence(line: str, known_inst: bool = False) -> bool:
    s = line.strip(); words = s.split(); n = len(words)
    if n < 2: return False
    if n > 6 and sum(1 for w in words if w[0].islower() and len(w) > 2) > 0.7 * n: return True
    w0 = words[0].lower().rstrip(",;:")
    if w0 in _SENT_W1 or f"{w0} {words[1].lower()}" in _SENT_W2:
        return not (n <= 8 and (known_inst or has_inst_keyword(s)))
    return s.count(". ") >= 2 or (";" in s and n > 8) or ("et al." in s and bool(_CIT_RE.search(s)))


def is_noise(line: str, known_inst: bool = False) -> bool:
    s = line.strip()
    if len(s) < 4 or len(s) > 200 or not s.strip("0123456789 \t.,;:†‡∗*"): return True
    if s.lower().startswith(_NOISE_PREFIX) or ("@" in s and s.split(None, 1)[0].count("@") == 1) or (s[0].isdigit() and _ARXIV_START_RE.match(s)):
        return True
    return looks_like_sentence(s, known_inst=known_inst)


def clean_affiliation(s: str) -> str:
    s = s.strip().lstrip("0123456789,†‡∗*§¶∥ ")
    if s and s[0] in ")].": s = s[1:].lstrip()
    s = s.rstrip("0123456789,†‡∗*§¶ ").replace("{", "").replace("}", "")
    if "  " in s or "\t" in s: s = " ".join(s.split())
    s = s.strip(".,;:- ")
    return s[:-7] if len(s) > 7 and s[-7:].lower() == " intern" else s


def split_numbered_affiliations(line: str) -> list[str]:
    if not _DIGIT_RE.search(line): return [line]
    if len(p := _SPLIT_C_RE.split(line)) > 1: return p
    return p if len(p := _SPLIT_S_RE.split(line)) > 1 else [line]


def add_candidate(affiliations: set[str], text: str, known_inst: bool = False) -> None:
    parts = split_numbered_affiliations(text); single = known_inst and len(parts) == 1
    for part in parts:
        c = clean_affiliation(part)
        if 3 < len(c) < 150 and (single or has_inst_keyword(c)) and not looks_like_sentence(c, known_inst=True):
            affiliations.add(c)


def _is_author_line(line: str) -> bool:
    s = line.strip()
    if len(s) < 5 or s[0] in "0123456789†‡∗*§¶": return False
    words = _ALPHA_RE.findall(s)
    return len(words) >= 3 and (sum(1 for w in words if w[0].isupper()) / len(words)) >= 0.6 and (len(words) >= 4 or s.count(",") >= 2)


def extract_positional_affiliations(lines: list[str]) -> list[str]:
    author_end = -1
    for i, line in enumerate(lines):
        if i == 0 or not (s := line.strip()): continue
        if _is_author_line(s): author_end = i
        elif author_end >= 0: break
    if author_end < 0: return []
    out = []
    for line in lines[author_end + 1:author_end + 10]:
        if not (s := line.strip()): continue
        if _HEADER_STOP_RE.match(s): break
        if len(s) < 100 and not is_noise(s) and not _is_author_line(s) and len(c := clean_affiliation(s)) > 3: out.append(c)
    return out


def extract_affiliations(text: str) -> list[str]:
    header_lines: list[str] = []; pos = 0
    for i in range(82):
        nl = text.find("\n", pos); line = text[pos:nl] if nl >= 0 else text[pos:]
        if i > 3 and (s0 := line.strip()) and s0[0] in "aAiIsSoO1" and _HEADER_STOP_RE.match(s0): break
        header_lines.append(line)
        if nl < 0: break
        pos = nl + 1
    scan_n = max(len(header_lines), 60); affiliations: set[str] = set(); seen_lines: set[str] = set()
    if _AC_FIND_LINES is not None:
        sbuf = getattr(_TLS, "spans", None)
        if sbuf is None: sbuf = _TLS.spans = (ctypes.c_int32 * 256)()
        is_asc = text.isascii(); b = text.encode("ascii") if is_asc else text.encode("utf-8")
        for k in range(_AC_FIND_LINES(_INST_AC, b, len(b), scan_n, sbuf, 128)):
            s = (text[sbuf[k * 2]:sbuf[k * 2 + 1]] if is_asc else b[sbuf[k * 2]:sbuf[k * 2 + 1]].decode("utf-8", "ignore")).strip()
            if 4 <= len(s) <= 200 and not is_noise(s, known_inst=True): seen_lines.add(s); add_candidate(affiliations, s, known_inst=True)
        if not is_asc:
            for raw in text.split("\n", scan_n)[:scan_n]:
                s = raw.strip()
                if s and s not in seen_lines and not s.isascii() and 4 <= len(s) <= 200 and any(k in s.lower() for k in _NON_ASCII_KWS) and not is_noise(s, known_inst=True):
                    seen_lines.add(s); add_candidate(affiliations, s, known_inst=True)
    else:
        for raw in text.split("\n", scan_n)[:scan_n]:
            if 4 <= len(s := raw.strip()) <= 200 and has_inst_keyword(s) and not is_noise(s, known_inst=True):
                seen_lines.add(s); add_candidate(affiliations, s, known_inst=True)
    for raw in header_lines:
        if (s := raw.strip()) and s not in seen_lines and s[0] in "0123456789[({":
            c = clean_affiliation(s)
            if 4 <= len(c) <= 120 and c[0].isupper() and not is_noise(c): add_candidate(affiliations, c)
    if "©" in text:
        for m in _COPYRIGHT_RE.findall(text):
            if len(c := clean_affiliation(m)) > 3 and has_inst_keyword(c): affiliations.add(c)
    if not affiliations: affiliations.update(extract_positional_affiliations(header_lines))
    final, final_low = [], []
    for a in sorted(affiliations, key=len, reverse=True):
        al = a.lower()
        if not any(al in bl for bl in final_low): final.append(a); final_low.append(al)
    return sorted(final)


if __name__ == "__main__":
    text = sys.stdin.read()
    print(json.dumps({"affiliations": extract_affiliations(text) if len(text.strip()) >= 50 else []}, ensure_ascii=False))
