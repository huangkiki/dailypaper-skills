#!/usr/bin/env python3
"""Write GitHub Trending + project discovery results as a bilingual Obsidian note."""
from __future__ import annotations

import argparse, json, sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "_shared"))
from user_config import obsidian_vault_path, paths_config

PERIOD_LABEL, PERIOD_UNIT = {"daily": "日榜", "weekly": "周榜", "monthly": "月榜"}, {"daily": "今日", "weekly": "本周", "monthly": "本月"}
EN_PERIOD_LABEL, EN_PERIOD_UNIT = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly"}, {"daily": "today", "weekly": "this week", "monthly": "this month"}


def log(msg: str) -> None: print(msg, file=sys.stderr, flush=True)
def target_dir() -> Path: return obsidian_vault_path() / paths_config().get("github_trending_folder", "GitHubTrending")
def md_escape(text: str) -> str: return text.replace("|", "\\|").replace("\n", " ").strip()


def note_filename(period: str, today: date, output_language: str = "zh") -> str:
    label = (" " + EN_PERIOD_LABEL[period]) if output_language == "en" else PERIOD_LABEL.get(period, "榜单")
    if period == "weekly":
        iso = today.isocalendar()
        return f"{iso.year}-W{iso.week:02d} GitHub{label}.md"
    return f"{today.isoformat()} GitHub{label}.md"


def build_markdown(repos: list[dict], period: str, today: date, projects: dict | None = None, output_language: str = "zh") -> str:
    if output_language not in {"zh", "en"}: raise ValueError("output_language must be zh or en")
    en = output_language == "en"
    unit = EN_PERIOD_UNIT[period] if en else PERIOD_UNIT.get(period, "")
    label = EN_PERIOD_LABEL[period] if en else PERIOD_LABEL.get(period, "榜单")
    relevant = [r for r in repos if r.get("relevant")]
    lines = [
        "---", f"date: {today.isoformat()}", "type: github-trending", f"period: {period}", "tags: [github, trending]", "---", "",
        f"# GitHub {label} · {today.isoformat()}", "",
        (f"> {len(repos)} trending repositories {unit}; **{len(relevant)}** match your research interests." if en
         else f"> {unit} star 涨得最快的 {len(repos)} 个项目，其中 **{len(relevant)}** 个与你的研究方向相关。"), "",
    ]
    if relevant:
        lines.extend(["## 🎯 Relevant to your research" if en else "## 🎯 与研究方向相关", ""])
        for r in relevant:
            kws = (", " if en else "、").join(r.get("matched_keywords", []))
            lang = f" · `{r['language']}`" if r.get("language") else ""
            tot = f" (total {r['stars_total']:,})" if en else f"（累计 {r['stars_total']:,}）"
            lines.append(f"- **[{r['repo']}]({r['url']})** — ⭐ +{r['stars_period']:,} {unit}{tot}{lang}")
            if r.get("description"): lines.append(f"  - {r['description']}")
            if kws: lines.append(f"  - {'Matched keywords' if en else '命中关键词'}: {kws}")
        lines.append("")

    if projects is not None:
        lines.extend([
            "## New simulation projects and ecosystem updates" if en else "## 仿真新项目与生态更新", "",
            (f"Search window: {projects['start_date']} to {projects['end_date']}; topic-based discovery, not a fixed project list." if en
             else f"检索范围：{projects['start_date']} 至 {projects['end_date']}；按主题发现，不限已知项目名。"),
            ("At most 10 results per query; coverage is not exhaustive. A code push is not a release." if en
             else "每个检索式最多取 10 项，不保证穷尽；代码推送不等于新版本发布。"), "",
        ])
        if projects.get("status") != "complete":
            lines.extend(["> Some searches failed or returned incomplete results; an empty list does not prove there are no new projects." if en
                          else "> 部分检索失败或结果不完整；空列表不能证明没有新项目。", ""])
        for key, heading in (("new_projects", "Newly created" if en else "期间新建"), ("recently_updated", "Recently updated" if en else "已有项目近期更新")):
            lines.extend([f"### {heading}", ""])
            items = projects.get(key, [])
            for repo in items:
                det = (f"(⭐ {repo['stars']:,}; created {repo['created_at'][:10]}; pushed {repo['pushed_at'][:10]})" if en
                       else f"（⭐ {repo['stars']:,}；创建 {repo['created_at'][:10]}；推送 {repo['pushed_at'][:10]}）")
                lines.append(f"- [{repo['repo']}]({repo['url']}) — {md_escape(repo['description'])} {det}")
            if not items: lines.append("No projects returned by this search." if en else "本次检索未返回项目。")
            lines.append("")

    lines.extend([
        f"## 📊 Full {label.lower()} ranking" if en else f"## 📊 完整{label}", "",
        (f"| # | Repository | Stars {unit} | Total stars | Language | Relevant | Description |" if en else f"| # | 项目 | {unit}新增⭐ | 累计⭐ | 语言 | 相关 | 简介 |"),
        "| --- | --- | ---: | ---: | --- | :---: | --- |",
    ])
    for r in repos:
        desc = md_escape(r.get("description", ""))
        lines.append(f"| {r['rank']} | [{md_escape(r['repo'])}]({r['url']}) | +{r['stars_period']:,} | {r['stars_total']:,} | {r.get('language','')} | {'✅' if r.get('relevant') else ''} | {(desc[:79] + '…') if len(desc) > 80 else desc} |")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines.extend(["", f"*Generated {ts} · Source: github.com/trending?since={period}*" if en else f"*生成于 {ts} · 数据源 github.com/trending?since={period}*", ""])
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", type=Path); p.add_argument("--projects", type=Path)
    p.add_argument("--period", choices=tuple(PERIOD_LABEL), default="weekly")
    p.add_argument("--output-language", choices=("zh", "en"), default="zh")
    args = p.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    projects = json.loads(args.projects.read_text(encoding="utf-8")) if args.projects else None
    if not data and projects is None:
        log("⚠️  Empty input; no note generated" if args.output_language == "en" else "⚠️  输入为空，未生成笔记"); return 1
    period = data[0].get("period", args.period) if data else args.period
    out_dir = target_dir(); out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / note_filename(period, date.today(), args.output_language)
    out_path.write_text(build_markdown(data, period, date.today(), projects, args.output_language), encoding="utf-8")
    print(str(out_path)); return 0


if __name__ == "__main__":
    raise SystemExit(main())
