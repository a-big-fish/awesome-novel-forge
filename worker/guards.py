# -*- coding: utf-8 -*-
"""批内护栏:预算 / 轮数上限 / 自动达标。红牌不再人工驳回,而是驱动作者返修。"""

def evaluate(red_cards, reader_avg, round_no, cfg, cost_yuan):
    """cfg: {loop_max, budget_yuan, auto_pass_score}; round_no 从 1 计。
    优先级:预算 > 轮数 > 分数达标。红牌只影响是否继续返修。"""
    if cost_yuan > cfg["budget_yuan"]:
        return {"action": "human", "reason": f"成本熔断:本批已花 {cost_yuan:.1f} 元,超预算 {cfg['budget_yuan']} 元,等待人工确认"}
    if round_no >= cfg["loop_max"]:
        return {"action": "human", "reason": f"循环轮数达上限 {cfg['loop_max']},转人工决策"}
    if red_cards:
        names = ";".join(f"{c.get('type','?')}@ch{c.get('chapter','?')}" for c in red_cards)
        return {"action": "revise", "reason": f"审稿红牌 {len(red_cards)} 处({names}),进入第 {round_no + 1} 轮修订"}
    if reader_avg is not None and reader_avg >= cfg["auto_pass_score"]:
        return {"action": "auto_pass", "reason": f"读者均分 {reader_avg:.1f} ≥ {cfg['auto_pass_score']} 且无红牌"}
    return {"action": "revise", "reason": f"读者均分 {reader_avg:.1f} 未达标,进入第 {round_no + 1} 轮修订"}
