#!/usr/bin/env python3
"""arXiv Atom XML -> JSON parser (stdlib only)."""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET

_ATOM, _ARXIV = "{http://www.w3.org/2005/Atom}", "{http://arxiv.org/schemas/atom}"


def parse(xml_text: str) -> list[dict]:
    papers: list[dict] = []
    for e in ET.fromstring(xml_text).findall(f"{_ATOM}entry"):
        t_el, s_el = e.find(f"{_ATOM}title"), e.find(f"{_ATOM}summary")
        if t_el is None or s_el is None: continue
        id_el, pub_el, cat_el = e.find(f"{_ATOM}id"), e.find(f"{_ATOM}published"), e.find(f"{_ARXIV}primary_category")
        url = (id_el.text or "").strip() if id_el is not None else ""
        aid = url.split("/abs/")[-1] if "/abs/" in url else ""
        names = [nel.text.strip() for a in e.findall(f"{_ATOM}author") if (nel := a.find(f"{_ATOM}name")) is not None and nel.text]
        affils = {af.text.strip() for a in e.findall(f"{_ATOM}author") for af in a.findall(f"{_ARXIV}affiliation") if af.text and af.text.strip()}
        papers.append({
            "title": " ".join((t_el.text or "").split()), "authors": ", ".join(names),
            "affiliations": ", ".join(sorted(affils)) if affils else "", "abstract": " ".join((s_el.text or "").split()),
            "url": url, "pdf": f"https://arxiv.org/pdf/{aid}" if aid else "",
            "date": ((pub_el.text or "")[:10]) if pub_el is not None else "",
            "score": 0, "category": cat_el.get("term", "") if cat_el is not None else "", "source": "arxiv",
        })
    return papers


if __name__ == "__main__":
    raw = sys.stdin.read()
    if not raw.strip(): print("[]"); raise SystemExit(0)
    try: print(json.dumps(parse(raw), ensure_ascii=False))
    except ET.ParseError as err: print(f"XML parse error: {err}", file=sys.stderr); print("[]"); raise SystemExit(1)
