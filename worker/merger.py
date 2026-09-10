# -*- coding: utf-8 -*-
"""反馈包合并:读者×N + 审稿 → 审稿反馈/第XX批_NN-MM章反馈汇总.md
不做仲裁:矛盾意见原样并列,标注 [矛盾点] 供作者酌情。"""
import json, pathlib

def merge(feedbacks, review, feedback_dir, batch_label):
    """feedbacks: [{role, score, abandon_risk, payload}]; review: {verdict, red_cards, notes}"""
    bdir = pathlib.Path(feedback_dir); bdir.mkdir(parents=True, exist_ok=True)
    males = [f for f in feedbacks if f["role"] == "reader-m"]
    females = [f for f in feedbacks if f["role"] == "reader-f"]
    avg_m = round(sum(f["score"] for f in males) / len(males), 2) if males else None
    avg_f = round(sum(f["score"] for f in females) / len(females), 2) if females else None
    avg = round(sum(f["score"] for f in feedbacks) / len(feedbacks), 2) if feedbacks else None

    # 矛盾点:同一章节出现方向相反的节奏意见(演示规则,后续可加语义判断)
    by_ch = {}
    for f in feedbacks:
        for c in f["payload"].get("comments", []):
            by_ch.setdefault(c.get("chapter"), []).append((f["role"], c))
    conflicts = []
    for ch, items in by_ch.items():
        speeds = {i[1].get("pace") for i in items if i[1].get("pace")}
        if {"slow", "fast"} <= speeds:
            conflicts.append({"chapter": ch, "opinions": [i[1]["note"] for i in items]})

    packed = {"avg": avg, "avg_male": avg_m, "avg_female": avg_f,
              "review": review, "conflicts": conflicts, "feedbacks": feedbacks}
    # 结构化数据保留在 Markdown 的 json 代码块里,便于 Agent 与 UI 解析。
    lines = [f"# {batch_label}反馈汇总", "", "```json",
             json.dumps(packed, ensure_ascii=False, indent=2), "```", ""]
    lines.append(f"均分:全部 {avg} | 男频 {avg_m} | 女频 {avg_f}")
    if conflicts:
        lines.append("")
        lines.append("## [矛盾点] 读者意见方向相反,由作者酌情")
        for c in conflicts:
            lines.append(f"- 第{c['chapter']}章:" + ";".join(c["opinions"]))
    lines += ["", "## 审稿结论"]
    lines.append(f"verdict: {review['verdict']}(红牌 {len(review['red_cards'])} 处)")
    for rc in review["red_cards"]:
        lines.append(f"- [{rc['type']}] 第{rc['chapter']}章 「{rc['quote']}」 → {rc['fix_hint']}")
    lines += ["", "## 读者意见原文"]
    for f in feedbacks:
        lines.append(f"### {f['role']}(均分 {f['score']},弃读风险 {f['abandon_risk']})")
        for c in f["payload"].get("comments", []):
            lines.append(f"- 第{c.get('chapter','?')}章 「{c.get('quote','')}」 {c.get('note','')}")
    (bdir / f"{batch_label}反馈汇总.md").write_text("\n".join(lines), encoding="utf-8")
    return packed
