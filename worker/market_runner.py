# -*- coding: utf-8 -*-
"""市场风向 Agent 执行器。

MarketRunner 调用 codex exec;MockMarketRunner 用于测试与离线演示。
两者接口一致:run(job) -> dict(exit_code, report_path, session_id, tokens)
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime

from market import snapshot_store
from market.aggregate import run_rank_aggregate
from market.collectors.fanqie import collect_fanqie_facts
from market.collectors.hot_sources import collect_hot_sources, write_digest
from market.cancellation import JobCancelled, check_cancelled, terminate_process_tree
from market.model_config import require_model_config
from market.profiles import FANQIE_LONG, get_profile
from market.stats import build_l1_stats

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT_FILE = ROOT / "prompt" / "_template" / "platform_researcher.md"
SHARD_PROMPT_FILE = ROOT / "prompt" / "_template" / "platform_analysis_shard.md"
REPORT_DIR = pathlib.Path(__file__).resolve().parents[2] / "风向报告"
SOURCES = list(FANQIE_LONG.sources)
TASK_CONTENT = FANQIE_LONG.task_content
MODEL_API_KEY_ENV = "NOVEL_CREATOR_MODEL_API_KEY"

STATS_FILE_DESCRIPTIONS = {
    "summary": "summary.csv：全部/阅读榜合计/新书榜合计/男频合计/女频合计/各榜单的 n、在读与字数中位/均值/分位、状态、标签、阈值计数",
    "category_stats": "category_stats.csv：group=全样本 或 group=<榜单名，如 男频阅读榜> 的题材统计（含全样本/分榜的中位、分位、阈值计数、top1）",
    "category_pivot": "category_pivot.csv：每个题材的 全样本 / 阅读榜 / 新书榜 中位对照",
    "data_quality": "data_quality.csv：字段完整性（标题/作者/题材/在读/字数/状态/标签/简介）",
    "word_buckets": "word_buckets.csv：各范围字数区间分布（n、pct）",
    "tag_frequency": "tag_frequency.csv：各范围标签频次（仅已标注样本）",
    "category_top_books": "category_top_books.csv：各题材按在读前 5（全样本与分榜）",
    "books": "books.csv：全量逐条榜单（榜单/频道/题材/排名/书名/作者/状态/在读/字数/标签/bookId）",
    "analysis_brief": "analysis_brief.md：**首选整读**——全量统计 + 各题材 Top 代表作与新书高位作品 + 标签/简介摘录（由 CSV 生成）",
    "readme": "README.md：列名与口径说明",
}


def configured_models(model_config):
    """返回按优先级排列的请求模型；兼容旧版单 MODELNAME 配置。"""

    models = []
    for item in model_config.get("MODELS") or []:
        name = str(item.get("name", "") if isinstance(item, dict) else item).strip()
        if name and name not in models:
            models.append(name)
    legacy = str(model_config.get("MODELNAME", "")).strip()
    if legacy and legacy not in models:
        models.insert(0, legacy)
    return models


def model_provider_args(model_config, model_name=None):
    """生成单次 Codex CLI 的 Provider 参数；API Key 永不进入命令行。"""

    model_name = model_name or model_config["MODELNAME"]
    return [
        "--ignore-user-config",
        "--model", model_name,
        "-c", 'model_provider="novel_creator"',
        "-c", 'model_providers.novel_creator.name="Novel Creator Gateway"',
        "-c", f'model_providers.novel_creator.base_url={json.dumps(model_config["BASEURL"])}',
        "-c", f'model_providers.novel_creator.env_key="{MODEL_API_KEY_ENV}"',
        "-c", 'model_providers.novel_creator.wire_api="responses"',
        "-c", "model_providers.novel_creator.requires_openai_auth=false",
    ]


def model_process_env(model_config, base_env=None):
    child_env = dict(base_env if base_env is not None else os.environ)
    child_env[MODEL_API_KEY_ENV] = model_config["APIKEY"]
    return child_env

class BaseMarketRunner:
    def run(self, job, on_event=None):
        raise NotImplementedError

def total_tokens_from_log(log_path):
    """从 codex exec --json 日志里取本次任务的最大 token 用量。

    codex 的 turn.completed 事件只给 input_tokens／output_tokens，没有 total_tokens
    （见 codex_activity 的同一处理），因此两者都要支持；缺回退会让成本统计恒为 0。
    """

    tokens = 0

    def walk(value):
        nonlocal tokens
        if isinstance(value, dict):
            usage = value.get("total_token_usage") or value.get("usage") or {}
            if isinstance(usage, dict):
                total = usage.get("total_tokens")
                if total is None and ("input_tokens" in usage or "output_tokens" in usage):
                    total = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
                if total is not None:
                    try:
                        tokens = max(tokens, int(total or 0))
                    except (TypeError, ValueError):
                        pass
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    path = pathlib.Path(log_path)
    if not path.exists():
        return 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            walk(json.loads(line))
        except Exception:
            continue
    return tokens


def codex_activity(value):
    """把 codex exec --json 的一条 JSONL 事件压成 UI 可读文本。"""
    if not isinstance(value, dict):
        return ""
    event_type = value.get("type", "")
    item = value.get("item") or {}
    if event_type == "thread.started":
        return f"会话已建立:{value.get('thread_id', '')}"
    if event_type == "turn.started":
        return "Codex 回合开始"
    if event_type in ("item.started", "item.updated"):
        kind = item.get("type", "item")
        action = "正在执行" if event_type == "item.started" else "更新"
        if kind == "command_execution" and item.get("command"):
            return f"{action}命令:{(item.get('command') or '').replace(chr(10), ' ')[:220]}"
        if kind == "web_search" and item.get("query"):
            return f"{action}搜索:{item.get('query')}"
        if kind == "reasoning":
            text = (item.get("text") or item.get("summary") or "").replace("\n", " ")
            return f"{action}推理:{text[:220]}"
        return f"{action}:{kind}"
    if event_type == "item.completed":
        kind = item.get("type", "item")
        if kind == "command_execution":
            text = (item.get("command") or "").replace("\n", " ")
            return f"命令完成:{text[:220]}"
        if kind == "web_search" and item.get("query"):
            return f"搜索完成:{item.get('query')}"
        if kind == "reasoning":
            text = (item.get("text") or item.get("summary") or "").replace("\n", " ")
            return f"推理:{text[:220]}"
        if kind == "agent_message":
            text = (item.get("text") or "").replace("\n", " ")
            return f"输出:{text[:220]}"
        return f"完成:{kind}"
    if event_type == "turn.completed":
        usage = value.get("usage") or {}
        tokens = usage.get("total_tokens")
        if tokens is None:
            tokens = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
        return f"回合完成,tokens:{tokens}"
    if event_type in ("error", "turn.failed", "stream.error"):
        detail = value.get("message") or item.get("text") or "未知错误"
        return f"Codex 错误:{detail}"
    return ""


def _first_body_line(text: str) -> str:
    """取 YAML front matter 之后的第一条非空正文行。"""

    stripped = text.lstrip("\ufeff").lstrip()
    body = stripped
    if stripped.startswith("---"):
        match = re.search(r"\n---\s*\n", stripped[3:])
        if match:
            body = stripped[3 + match.end():]
    for line in body.splitlines():
        if line.strip():
            return line.strip()
    return ""


def has_third_party_disclaimer(text: str) -> bool:
    """首行必须有 L2/L3 第三方来源风险提示（权重较低、存在不可信风险）。"""

    first = _first_body_line(text)
    return ("第三方" in first and "L2" in first and "L3" in first
            and ("不可信" in first or "风险" in first))


def validate_report(path, profile_key=None):
    """验证 Codex 产出的报告具备最小可用结构。

    报告正文的章节结构以当前 skill 的 Phase 4 模板为准（上游更新模板即生效），
    这里只做通用底线校验：YAML front matter（title/date）、足够章节、足够长度，
    以及正文首行的 L2/L3 第三方来源风险声明。
    """

    profile = get_profile(profile_key) if profile_key else None
    label = profile.display_name if profile else "市场报告"
    text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    stripped = text.lstrip("\ufeff").lstrip()
    has_front_matter = stripped.startswith("---") and "\n---" in stripped[3:]
    lowered = text.lower()
    headings = [line for line in text.splitlines() if re.match(r"^#{2,3}\s+\S", line)]
    checks = [
        has_front_matter and "title:" in lowered and "date:" in lowered,
        len(headings) >= 3,
        len(text) >= 500,
        has_third_party_disclaimer(text),
    ]
    if not all(checks):
        raise ValueError(
            f"{label}报告结构校验失败：需要 YAML front matter（title/date）、"
            "至少 3 个二/三级标题且不少于 500 字符（正文按当前 oh-story skill 的扫榜模板结构），"
            "并在 front matter 之后的正文首行声明「L2/L3 数据来自第三方榜单、存在不可信风险、权重较低」"
        )


def analysis_sandbox_args():
    """分析阶段硬禁网：模型只读服务侧已采集的事实，子命令无法访问网络。

    `web_search="disabled"` 关闭 Codex 0.177+ 默认附带的 web_search 工具：
    不仅分析阶段不能联网，也避免不支持该工具的第三方网关返回 400。
    """

    return [
        "--sandbox", "workspace-write",
        "-c", "sandbox_workspace_write.network_access=false",
        "-c", 'web_search="disabled"',
        "-c", 'windows.sandbox="unelevated"',
    ]


def publish_report(staged_path, report_path, profile_key=None):
    """校验成功后原子替换正式报告，失败时保留旧报告。"""

    staged_path = pathlib.Path(staged_path)
    report_path = pathlib.Path(report_path)
    validate_report(staged_path, profile_key)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path.replace(report_path)
    return report_path


def user_log_path_for(report_path):
    """用户可读日志与正式报告同名绑定，但统一存放在 logs/。"""

    report_path = pathlib.Path(report_path)
    return report_path.parent / "logs" / f"{report_path.stem}.log.md"


def _display_time(value):
    text = value.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    return f"{text[:-2]}:{text[-2:]}"


def write_user_log(*, report_path, period, started_at, finished_at, result, task_content=TASK_CONTENT):
    """覆盖写入一份与当前正式报告对应的精简生成记录。"""

    report_path = pathlib.Path(report_path)
    path = user_log_path_for(report_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    seconds = max(0, int((finished_at - started_at).total_seconds()))
    minutes, remain = divmod(seconds, 60)
    duration = f"{minutes}分{remain}秒" if minutes else f"{remain}秒"
    content = "\n".join([
        "# 生成记录",
        "",
        f"- 报告周期：{period}",
        f"- 任务开始：{_display_time(started_at)}",
        f"- 任务内容：{task_content}",
        f"- 任务完成：{_display_time(finished_at)}",
        f"- 执行结果：{result}",
        f"- 对应报告：{report_path.name}",
        f"- 执行耗时：{duration}",
        "",
    ])
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    return path

def build_task_prompt(prompt_path, date_text, report_path, work_dir=None, profile_key=None,
                      collection_manifest=None, aggregate_path=None, support=None, stats=None,
                      shard_files=None, depth="fast"):
    """装配平台雷达的分析提示词。

    采集与聚合已由服务侧完成：提示词只给事实/聚合/统计CSV/L2-L3 摘要路径，不给外网 URL，
    报告章节结构以当前 oh-story skill 的 Phase 4 模板为准。

    depth="fast"：先整读 analysis_brief.md + 工具预算 25–30 次（默认）；
    depth="deep"：放开工具预算与篇幅，要求覆盖 L2/L3 全部可用子块（含词云），恢复完整深度。
    """

    profile = get_profile(profile_key)
    system_prompt = pathlib.Path(prompt_path).read_text(encoding="utf-8")
    work_dir = pathlib.Path(work_dir or (pathlib.Path(report_path).parent / "work" / date_text))
    skill_prompt = profile.skill_path.read_text(encoding="utf-8")
    market_references = [path.read_text(encoding="utf-8") for path in profile.reference_paths]
    collection_manifest = collection_manifest or {
        "status": "not-run",
        "fact_files": [],
        "error": "仅构建提示词，尚未执行采集器",
    }
    facts = collection_manifest.get("fact_files") or []
    fact_block = "\n".join(f"- {path}" for path in facts) or "- 无；必须在报告中标记采集事实缺失"
    lines = [
        system_prompt,
        "以下是本机 oh-story 扫描 Skill（当前版本，随本机更新；热更换）与本项目口径，必须共同遵守：",
        skill_prompt,
        *market_references,
        f"市场配置：{profile.key}（{profile.market} / {profile.scope}）",
        f"目标日期：{date_text}",
        "职责边界：榜单采集与聚合已由平台雷达服务侧完成（你接手 Phase 3 数据分析与 Phase 4 报告）。"
        "只读下方列出的文件，不要访问任何网址、不要执行 node / agent-browser / 抓包命令；"
        "不要重新执行上游文档中的 agent-browser/CDP 采集步骤，不得绕过采集结果自行编造榜单事实。",
        f"采集状态：{collection_manifest.get('status', 'unknown')}",
        f"采集错误：{collection_manifest.get('error') or '无'}",
        "本次 L1 事实文件（oh-story 采集的官方榜单事实，最高优先级）：",
        fact_block,
    ]
    if aggregate_path:
        lines.append(f"L1 聚合结果（oh-story aggregate-rank.js 产物，优先读这份）：{aggregate_path}")
    else:
        lines.append("L1 聚合结果：本次未生成；可直接读上面的原始榜单文件自行汇总。")
    if stats and stats.get("files"):
        desc = STATS_FILE_DESCRIPTIONS
        lines.append("确定性统计 CSV（脚本已从 L1 逐条算出；报告中所有数字必须直接引用，不得心算/估算）：")
        for key, path in stats["files"].items():
            if key in desc:
                lines.append(f"- {desc[key]} → {path}")
        if "analysis_brief" in stats["files"]:
            if depth == "deep":
                lines.append("analysis_brief.md 是脚本生成的起点（全量数字 + 各题材 Top 代表作与简介摘录）；"
                             "深度模式允许、也鼓励回原始榜单 / 聚合 / L2-L3 摘要核对全部细节。")
            else:
                lines.append("请**先整读 analysis_brief.md**（全量数字 + 各题材 Top 代表作与简介摘录），再按需查 CSV 核对；"
                             "不要逐条重读 4 份原始榜单。")
    else:
        lines.append("确定性统计 CSV：本次未生成（如需具体数字，只能引用原始事实文件中的逐条字段，不得心算中位/均值/分位）。")
    if shard_files:
        lines.append("分区分析稿（子代理已基于同一批 L1 事实写成；直接作为素材整合，数字仍以 CSV 为准）：")
        for item in shard_files:
            if isinstance(item, dict):
                lines.append(f"- {item.get('title', '分区稿')}：{item.get('path', '')}")
            else:
                lines.append(f"- {item}")
    suffix = ""
    if support and support.get("digest_path"):
        lines += [
            "L2/L3 补充数据（权重低于 L1，只能解释与补充，不得推翻或与 L1 混算）：",
            f"- 结构化摘要：{support['digest_path']}",
            f"- 采集状态：{support.get('status')}（成功 {support.get('ok_count')}/{support.get('total_count')}）",
        ]
        gaps = support.get("gaps") or []
        if gaps:
            lines.append("- 已知缺口：" + "；".join(
                f"{gap.get('source_id')}（{gap.get('status')}）" for gap in gaps[:20]))
        suffix = ("\n- 已提供 L2/L3 摘要：在报告主体之后追加「大盘热度与趋势（L2/L3）」一节，"
                  "逐条标注【L2 全站聚合】或【L3 外部趋势】；与 L1 冲突时以 L1 为准并保留两方原值。")
    elif support and support.get("error"):
        suffix = ("\n- L2/L3 补充数据本期不可用（" + str(support.get("error"))[:200] + "）："
                  "在报告中写明缺口，不要编造全站热度或趋势。")
    else:
        suffix = "\n- L2/L3 补充数据本期未采集：省略该节并在数据缺口处说明。"

    if collection_manifest.get("reused"):
        collected_at = collection_manifest.get("snapshot_collected_at") or collection_manifest.get("finished_at", "")
        lines.append(
            f"数据时点：本次复用当日快照（采集于 {collected_at}）；"
            "报告 front matter 必须写 snapshot_time 并在正文说明数据采集时间。"
        )
    lines += [
        "本次调研工作区（中间文件只写这里的 scripts/、digests/ 子目录）：",
        str(work_dir),
        "请将最终报告写入下面这个绝对路径，不要输出报告全文到终端：",
        str(report_path),
        "报告写作要求：",
        "1. 正文主体按当前 skill 的 Phase 4 扫榜报告模板组织（以你读到的模板标题层级为准），"
        "不要另起一套与本模板冲突的章节结构。",
        "2. 在主体结构之后追加「大盘热度与趋势（L2/L3）」一节（无 L2/L3 数据则省略并说明）。"
        "这一节每条结论标注【L2 全站聚合】或【L3 外部趋势】，说明来源与数据日期，"
        "不得与 L1 的样本统计合成“综合热度”。" + suffix,
        "3. 报告开头 YAML front matter 至少包含 title、date、profile、collection_status、sources、snapshot_time。",
        "4. 明确区分【采集事实】【推断】【建议】。样本不足时按 skill 规则降低可行性；"
        "没有同口径上期基线就写“未比较”，不要把本期分布写成涨跌。",
        "5. 番茄当前采集事实不提供官方完读率。短篇报告可分析完读风险及代理信号，但必须把推断与事实分开，不得伪造完读率数值。",
        "6. 【强制】数据来源声明：YAML front matter 之后的第一行（必须在任何标题、任何正文之前）写一条引用块声明，"
        "例：> **数据来源声明**：本报告 L1 事实来自平台官方榜单采集；L2/L3 数据来自第三方榜单/聚合，存在不可信风险、权重较低，"
        "仅用于补充解释与交叉验证，不参与 L1 结论。该行必须同时包含「第三方」「L2」「L3」以及「不可信」或「风险」，否则报告校验不通过。",
        "7. 深度优先：篇幅不设上限，请做深入剖析（逐题材、逐代表作品、逐信号给出依据、反例/边界、失败点与验证动作）；"
        "允许适度冗余与旁支信息（杂音可容忍），但不得出现无法核对的书名、数字、排名或结论。",
        "8. 数字纪律：任何具体数字（中位数、均值、分位数、本数、阈值计数、字数中位、标签/状态计数、占比等）必须逐字来自 "
        "确定性统计 CSV 或原始事实文件的逐条字段；CSV 没有的细分指标写「未计算/无法确认」，不得心算或估算。"
        "分榜中位必须引用 category_pivot.csv 的 reads_median_read_wan / reads_median_new_wan（或 category_stats.csv 中 group=<榜单名> 的行）；"
        "总体/分榜/分频道数字引用 summary.csv 对应 scope 行；不要用全样本中位替代分榜中位。",
        *(["9. 效率与工具预算：数字已由脚本算好、代表作与简介已整理进 analysis_brief.md。请先整读简报；"
            "不要逐条读取 4 份原始榜单（740 行）；仅在核对某条作品完整信息时查 books.csv 或 raw 局部片段；"
            "不要重复读取同一文件或重算 CSV 里的数字；工具调用尽量不超过 25–30 次，把主要精力放在分析、归纳与写作上。"]
           if depth != "deep" else
           ["9. 深度模式（本篇按完整审阅标准写）：工具调用可到 120 次或更多，不要为省时间跳过核对；篇幅不设上限"
            "（建议不少于 4 万字 / 80KB 量级）。必须覆盖 L2/L3 摘要的全部可用子块——热点标签、题材升降、黑马 Top10、"
            "7 日上升最快、书名词云、L3 的 7/14/30 日汇总与当期榜单/升榜/上升最快，以及 L1 与 L2/L3 冲突对照、"
            "数据缺口与使用边界——不得合并省略。逐题材拆解要更深（存量 vs 新书分层、代表作品证据、新元素、失败风险、"
            "反例与边界）；「值得关注的方向」每个都写足市场依据、差异化、目标读者、可行性、失败风险、"
            "低成本验证、拆文对标与篇幅平台。允许适度冗余（杂音可容忍），但不得编造书名/数字/排名。"]),
        *(["10. 本次采用分区子代理：你只负责总编整合与定稿。优先读分区分析稿与 stats CSV；不要重复读四份原始榜单 740 行；"
            "仅当核对某条作品细节时查 books.csv 或 raw 片段；总工具调用尽量不超过 30 次。",
            "11. 必须覆盖分区稿中的高价值证据、反例与差异化观点，并形成跨频道的整体判断；不得只做抄录拼接。"
            "所有数字必须与 CSV 一致（分区稿若与 CSV 冲突，以 CSV 为准）；仍需完整覆盖模板全部小节。"] if shard_files else []),
    ]
    return "\n\n".join(lines)


# ---------------------------------------------------------------------------
# 分区子代理并行（map）→ 主代理整合（reduce）
# ---------------------------------------------------------------------------
def build_shard_prompts(template_path, date_text, work_dir, profile_key, collection_manifest,
                        aggregate_path=None, stats=None, support=None, output_dir=None):
    """为男频 / 女频 / 外部 L2L3 生成三个独立子代理提示词与输出文件信息。"""

    profile = get_profile(profile_key)
    work_dir = pathlib.Path(work_dir)
    output_dir = pathlib.Path(output_dir or (work_dir / "analysis"))
    output_dir.mkdir(parents=True, exist_ok=True)
    template = pathlib.Path(template_path).read_text(encoding="utf-8")
    skill_prompt = profile.skill_path.read_text(encoding="utf-8")
    market_refs = [path.read_text(encoding="utf-8") for path in profile.reference_paths]
    facts = [str(p) for p in (collection_manifest.get("fact_files") or [])]
    stats_files = (stats or {}).get("files") or {}
    common = [
        template,
        skill_prompt,
        *market_refs,
        f"市场配置：{profile.key}（{profile.market} / {profile.scope}）",
        f"目标日期：{date_text}",
        f"本次调研工作区：{work_dir}",
    ]
    if stats_files:
        common.append("确定性统计 CSV（数字必须逐字引用，不得心算/估算）：")
        for key, path in stats_files.items():
            if key in STATS_FILE_DESCRIPTIONS:
                common.append(f"- {STATS_FILE_DESCRIPTIONS[key]} → {path}")
    else:
        common.append("确定性统计 CSV 本次未生成：不要心算数字；只能引用原始事实文件的逐条字段。")
    if aggregate_path:
        common.append(f"L1 聚合（oh-story aggregate-rank.js 产物）：{aggregate_path}")

    def _shard(name, title, instructions):
        out_path = output_dir / f"shard_{name}.md"
        shard = {
            "name": name, "title": title,
            "out_path": str(out_path),
            "last_path": str(output_dir / f"shard_{name}.last.txt"),
            "log_path": str(output_dir / f"shard_{name}.codex.jsonl"),
            "stderr_path": str(output_dir / f"shard_{name}.stderr.log"),
        }
        prompt = "\n\n".join(common + [instructions, f"请把完整分区分析稿写入这个绝对路径（不要输出全文到终端）：{out_path}"])
        shard["prompt"] = prompt
        return shard

    shards = []
    for name, channel in (("male", "男频"), ("female", "女频")):
        chan_facts = [p for p in facts if channel in pathlib.Path(p).name]
        fact_block = "\n".join(f"- {p}" for p in chan_facts) or "- （未匹配到本频道 raw 文件，请用 books.csv 与 category_stats.csv）"
        instructions = (
            f"## 你的区域：{channel}（阅读榜 + 新书榜）\n\n"
            f"你只负责 **{channel}** 的 L1 事实分析：覆盖 `category_stats.csv` 中 group 为「{channel}阅读榜」「{channel}新书榜」的题材并集"
            "（按该频道的全样本在读中位从高到低排序）。双频题材（悬疑脑洞/科幻末世/游戏体育等）只分析"
            f"{channel} 的样本（{channel}阅读榜 + {channel}新书榜），不要用男女合并值代替；"
            "合并中位与「双频合计」仅可作为口径说明一笔带过。\n\n"
            f"本频道 L1 原始榜单（只读，可按需用 rg / Select-String 抽代表作与简介）：\n{fact_block}\n\n"
            f"## 分区稿必须包含（{channel}）\n"
            "1. `# " + channel + "分区分析稿`\n"
            "2. `## 范围与数据质量`：本频道 n、阅读/新书/合计的在读与字数中位（summary.csv）、标签与状态等；\n"
            "3. `## 题材逐项拆解`：逐个题材（覆盖本频道所有题材）给出：全样本/阅读/新书 中位、n、最高在读作品、"
            "新书高位样本（具体书名+在读+字数）、核心信号与元素、代表作品证据（标签/简介要点）、反例与边界。"
            "每题材 3–6 行，深度优先；\n"
            "4. `## 新题材信号`、`## 经典题材动态`、`## 新元素提取`、`## 关键数据洞察`（均限本频道；用具体作品与数字说话）；\n"
            "5. `## 值得关注的方向（" + channel + "候选 2–3 个）`：每个方向用 `### 方向N：...`，包含 市场依据 / 差异化定位 / 目标读者 / "
            "可行性 / 失败风险 / 低成本验证动作 / 建议拆文对标 / 篇幅与平台；\n"
            "6. `## 边界与反例`：样本限制、口径陷阱、反例作品。\n\n"
            "注意：本稿不要写 L2/L3（外部子代理负责）；不要写最终报告的 YAML front matter 或数据来源声明。"
        )
        shards.append(_shard(name, channel, instructions))

    # 外部 L2/L3 子代理
    support_lines = []
    if support and support.get("digest_path"):
        support_lines = [
            f"L2/L3 摘要文件：{support['digest_path']}",
            f"采集状态：{support.get('status')}（成功 {support.get('ok_count')}/{support.get('total_count')}）",
        ]
        gaps = support.get("gaps") or []
        if gaps:
            support_lines.append("已知缺口（逐条写进分区稿）：" + "；".join(
                f"{g.get('source_id')}（{g.get('status')}）" for g in gaps[:30]))
    else:
        support_lines = ["L2/L3 本期不可用：" + str((support or {}).get("error") or "未采集")]
    external_instructions = (
        "## 你的区域：外部 L2/L3（fanqiehub 全站聚合 + FanqieRankTracker 外部趋势）\n\n"
        + "\n".join(support_lines) + "\n\n"
        "只读上述摘要与 `summary.csv` / `category_pivot.csv` / `扫榜聚合.md` 作为对照；不要重写 L1 题材结论。\n\n"
        "## 分区稿必须包含\n"
        "1. `# 外部大盘（L2/L3）分析稿`；\n"
        "2. `## L2 全站聚合（fanqiehub）`：按摘要里的实际内容分小节（热点标签权重、题材升降、黑马 Top10（注明会员接口 403、仅首页内嵌）、"
        "上升最快作品、书名词云、更新/其他可核对指标）；每条标【L2 全站聚合】并注明来源日期与窗口；\n"
        "3. `## L3 外部趋势（FanqieRankTracker）`：按摘要实际内容整理 7/14/30 日题材分数、当期榜单/升榜样本、上升最快作品等；"
        "每条标【L3 外部趋势】并注明来源、日期、口径；\n"
        "4. `## L1 与 L2/L3 冲突对照`：用 `category_pivot.csv` 的 L1 中位与外部指标并列，保留双方原值，说明口径不同、不得合成；\n"
        "5. `## 数据缺口`：partial 状态、每个 forbidden/not_found 的来源、状态码与影响；\n"
        "6. `## 使用边界与权重声明`：L2/L3 来自第三方榜单/聚合，存在不可信风险、权重低于 L1；只作补充解释与交叉验证，不参与 L1 结论。\n\n"
        "格式要求：逐条以【L2 全站聚合】或【L3 外部趋势】开头；每条推断后给出边界；不要写 YAML front matter/全报告声明。"
    )
    shards.append(_shard("external", "外部 L2/L3", external_instructions))
    return shards


def run_analysis_shards(shards, *, codex_bin, work_dir, report_dir, provider_args, env, timeout,
                        cancel_event=None, on_event=None):
    """并行运行所有分区子代理（codex exec），等待完成并返回稿件与 token。"""

    work_dir = pathlib.Path(work_dir)
    started = time.monotonic()
    procs = []
    threads = []

    def _tail(path, limit=400):
        try:
            return pathlib.Path(path).read_text(encoding="utf-8", errors="replace")[-limit:]
        except Exception:
            return ""

    try:
        for shard in shards:
            for key in ("out_path", "last_path", "log_path", "stderr_path"):
                p = pathlib.Path(shard[key])
                p.parent.mkdir(parents=True, exist_ok=True)
                p.unlink(missing_ok=True)
            cmd = [
                codex_bin, "exec", "--json",
                *provider_args,
                *analysis_sandbox_args(),
                "--skip-git-repo-check",
                "-C", str(work_dir),
                "--add-dir", str(report_dir),
                "--output-last-message", shard["last_path"],
                "-",
            ]
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", cwd=str(work_dir), env=env,
            )
            procs.append(proc)

            def write_stdin(current_proc=proc, text=shard["prompt"]):
                try:
                    current_proc.stdin.write(text)
                    current_proc.stdin.flush()
                except Exception:
                    pass
                finally:
                    try:
                        current_proc.stdin.close()
                    except Exception:
                        pass

            def read_stdout(current_proc=proc, log_path=shard["log_path"]):
                with open(log_path, "w", encoding="utf-8") as fh:
                    for line in current_proc.stdout or []:
                        fh.write(line)
                        fh.flush()

            def read_stderr(current_proc=proc, err_path=shard["stderr_path"]):
                with open(err_path, "w", encoding="utf-8") as fh:
                    for line in current_proc.stderr or []:
                        fh.write(line)
                        fh.flush()

            for target in (write_stdin, read_stdout, read_stderr):
                th = threading.Thread(target=target, daemon=True)
                th.start()
                threads.append(th)
            if on_event:
                on_event(f"分区子代理[{shard['title']}] 已启动 (PID {proc.pid})，并行分析中")
    except Exception:
        for proc in procs:
            try:
                if proc.poll() is None:
                    terminate_process_tree(proc)
            except Exception:
                pass
        raise

    timed_out = False
    while any(proc.poll() is None for proc in procs):
        if cancel_event is not None and cancel_event.is_set():
            for proc in procs:
                try:
                    terminate_process_tree(proc)
                except Exception:
                    pass
            raise JobCancelled("用户已终止任务")
        if time.monotonic() - started > timeout:
            timed_out = True
            for proc in procs:
                try:
                    terminate_process_tree(proc)
                except Exception:
                    pass
            break
        time.sleep(0.3)
    for th in threads:
        th.join(timeout=3)

    failures = []
    for shard, proc in zip(shards, procs):
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        if proc.returncode != 0:
            failures.append(f"{shard['title']} 退出码 {proc.returncode}: {_tail(shard['stderr_path'])}")
            continue
        out = pathlib.Path(shard["out_path"])
        if not out.is_file() or out.stat().st_size < 200:
            failures.append(f"{shard['title']} 未写出有效分区稿 ({out})")
    if timed_out:
        raise RuntimeError(f"分区子代理超时（{timeout} 秒），已终止全部进程")
    if failures:
        raise RuntimeError("分区子代理失败：" + " | ".join(failures)[:3000])
    elapsed = round(time.monotonic() - started, 1)
    if on_event:
        on_event(f"分区子代理全部完成（{len(shards)} 个，用时 {elapsed:.0f} 秒）", phase="analyze")
    return {
        "files": [shard["out_path"] for shard in shards],
        "tokens": sum(total_tokens_from_log(shard["log_path"]) for shard in shards),
        "logs": [shard["log_path"] for shard in shards],
        "elapsed": elapsed,
    }


class MarketRunner(BaseMarketRunner):
    """真实执行器：流式读取 Codex CLI 的 JSONL 状态事件。"""

    def __init__(self, codex_bin="codex", prompt_path=None, report_dir=None, timeout=3600,
                 analysis_depth=None):
        """timeout 默认 3600 秒：允许深度优先的长篇报告（2400 秒曾出现 39.7 分钟贴线）。

        analysis_depth: fast（默认，analysis_brief + 工具预算）/ deep（放开预算，恢复全量深度）。
        未传时读取环境变量 MARKET_ANALYSIS_DEPTH，缺省 fast。
        """
        self.codex_bin = codex_bin
        self.prompt_path = pathlib.Path(prompt_path or PROMPT_FILE)
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)
        self.timeout = timeout
        raw_depth = (analysis_depth or os.environ.get("MARKET_ANALYSIS_DEPTH") or "fast").strip().lower()
        self.analysis_depth = "deep" if raw_depth in ("deep", "full", "slow") else "fast"

    def run(self, job, on_event=None):
        profile = get_profile(job.get("profile"))
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        log_dir = self.report_dir / ".logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = pathlib.Path(job.get("log_path") or log_dir / f"market-job-{job.get('id', 'latest')}.jsonl")
        stderr_path = pathlib.Path(job.get("stderr_path") or log_path.with_name("stderr.log"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch(exist_ok=True)
        stderr_path.touch(exist_ok=True)
        report_path = self.report_dir / f"{profile.report_prefix}_{date_text}.md"
        work_dir = self.report_dir / "work" / date_text / profile.key
        for name in ("raw", "scripts", "digests", "output"):
            (work_dir / name).mkdir(parents=True, exist_ok=True)
        staged_report = work_dir / "output" / report_path.name
        last_message = work_dir / ".market-last-message.txt"
        staged_report.unlink(missing_ok=True)

        model_config = require_model_config()
        def board_progress(board, progress):
            if on_event:
                on_event(f"{board}：{progress.get('current_category', '更新进度')}",
                         source="collector", board=board, progress=progress)

        cancel_event = job.get("cancel_event")
        check_cancelled(cancel_event)

        # 同日复用：同一 profile 当天已有有效 L1 快照时不再重复采集。
        snapshot = snapshot_store.load_l1_snapshot(self.report_dir, profile.key)
        reused = snapshot is not None
        if reused:
            collection = snapshot_store.restore_l1_snapshot(snapshot, work_dir / "raw")
            if on_event:
                on_event(
                    f"复用当日快照（{snapshot_store.day_key()}，采集于 "
                    f"{snapshot.get('finished_at', '未知')}），跳过榜单重复采集",
                    phase="collect",
                )
        else:
            collection = collect_fanqie_facts(profile, work_dir, log_path.parent, on_event,
                                              on_progress=board_progress,
                                              collector_mode=job.get("collector_mode", "http"),
                                              rank_workers=job.get("rank_workers"), cancel_event=cancel_event)
        check_cancelled(cancel_event)

        # L1 聚合：交给 oh-story 的 aggregate-rank.js（失败不阻断报告）。
        aggregate_path = None
        snapshot_aggregate = snapshot.get("aggregate_file") if reused else None
        if snapshot_aggregate and pathlib.Path(snapshot_aggregate).is_file():
            aggregate_path = pathlib.Path(snapshot_aggregate)
        if aggregate_path is None:
            aggregate_path = run_rank_aggregate(
                profile, collection.get("fact_files") or [],
                work_dir / "扫榜聚合.md", on_event=on_event,
            )
        if not reused:
            try:
                snapshot_store.save_l1_snapshot(self.report_dir, collection, aggregate_path=aggregate_path)
            except Exception as exc:
                if on_event:
                    on_event(f"保存当日快照失败（不影响本次报告）：{exc}", phase="collect")

        # 确定性统计 CSV：中位/均值/分位/阈值计数等由脚本算好，模型只引用。
        stats = None
        try:
            stats = build_l1_stats(collection.get("fact_files") or [],
                                   work_dir / "digests" / "stats")
            if on_event:
                on_event(f"确定性统计 CSV 已生成：{len(stats['files'])} 份 → {stats['dir']}", phase="collect")
        except Exception as exc:
            stats = None
            if on_event:
                on_event(f"统计 CSV 生成失败（报告不得自行心算数字）：{exc}", source="collector")

        # L2/L3 补充来源：服务侧采集，同日复用。
        support = snapshot_store.load_support_snapshot(self.report_dir)
        if support is not None:
            if on_event:
                on_event(f"复用当日 L2/L3 补充快照（{support.get('status')}）", phase="collect")
        else:
            if on_event:
                on_event("采集 L2/L3 补充来源（全站聚合 / 外部趋势）", phase="collect")
            try:
                collected_support = collect_hot_sources(work_dir, on_event=on_event, cancel_event=cancel_event)
                write_digest(work_dir, collected_support["payloads"], collected_support["manifest"])
                manifest_support = collected_support["manifest"]
                support = {
                    "manifest": manifest_support,
                    "digest_path": manifest_support.get("digest_file", ""),
                    "status": manifest_support.get("status"),
                    "ok_count": manifest_support.get("ok_count"),
                    "total_count": manifest_support.get("total_count"),
                    "gaps": manifest_support.get("gaps") or [],
                    "error": "",
                }
                try:
                    snapshot_store.save_support_snapshot(self.report_dir, work_dir)
                except Exception as exc:
                    if on_event:
                        on_event(f"保存 L2/L3 快照失败（不影响本次报告）：{exc}", phase="collect")
            except JobCancelled:
                raise
            except Exception as exc:
                support = {"digest_path": "", "status": "unavailable", "error": str(exc)}
                if on_event:
                    on_event(f"L2/L3 补充来源采集失败（不阻断 L1 报告）：{exc}", source="collector")

        check_cancelled(cancel_event)
        if on_event:
            on_event("榜单采集完成，正在准备报告分析", phase="analyze")

        use_local_codex = bool(model_config.get("USE_LOCAL_CODEX", False))
        models = [None] if use_local_codex else configured_models(model_config)
        if not models:
            raise RuntimeError("模型配置中没有可用模型")

        if on_event and use_local_codex:
            on_event("使用本机 Codex CLI 默认配置")
        child_env = dict(os.environ) if use_local_codex else model_process_env(model_config)

        # ---- 阶段一（map）：分区子代理并行分析，写分区稿 ----
        shard_files = []
        shard_tokens = 0
        shard_logs = []
        shard_dir = ""
        analysis_mode = "single"
        # 分区并行（实验）：默认关闭。开启方式：环境变量 MARKET_ANALYSIS_FANOUT=1。
        # 2026-12-22 实测：3 个子代理输出失控（单频道稿 100KB+、外部 52KB），19 分钟仍未收完，
        # 主代理整合反而更慢，因此默认走「analysis_brief.md + 工具预算」的单代理路线。
        fanout_enabled = os.environ.get("MARKET_ANALYSIS_FANOUT", "0").strip().lower() in ("1", "true", "yes", "on")
        if fanout_enabled:
            shards = build_shard_prompts(
                SHARD_PROMPT_FILE, date_text, work_dir, profile.key, collection,
                aggregate_path=aggregate_path, stats=stats, support=support,
            )
            for shard_attempt, shard_model in enumerate(models, start=1):
                check_cancelled(cancel_event)
                shard_provider_args = [] if use_local_codex else model_provider_args(model_config, shard_model)
                try:
                    if on_event:
                        label = "本机 Codex 默认" if use_local_codex else str(shard_model)
                        on_event(f"启动 {len(shards)} 个分区分析子代理（{label}），并行分析男频/女频/外部 L2L3", phase="analyze")
                    shard_result = run_analysis_shards(
                        shards, codex_bin=self.codex_bin, work_dir=work_dir, report_dir=self.report_dir,
                        provider_args=shard_provider_args, env=child_env, timeout=self.timeout,
                        cancel_event=cancel_event, on_event=on_event,
                    )
                    shard_files = [{"title": s["title"], "path": p}
                                   for s, p in zip(shards, shard_result["files"])]
                    shard_tokens += shard_result["tokens"]
                    shard_logs = shard_result["logs"]
                    shard_dir = str(work_dir / "analysis")
                    analysis_mode = "fanout"
                    break
                except JobCancelled:
                    raise
                except Exception as exc:
                    if on_event:
                        on_event(f"分区子代理执行失败：{str(exc)[:300]}", source="stderr")
                    if shard_attempt >= len(models):
                        raise RuntimeError("分区子代理全部失败：" + str(exc)[:3000]) from exc
                    if on_event:
                        on_event("切换下一个备用模型重跑分区子代理", source="stderr")
        depth = str(job.get("analysis_depth") or self.analysis_depth or "fast").strip().lower()
        depth = "deep" if depth in ("deep", "full", "slow") else "fast"
        if on_event:
            on_event(f"分析档位：{'deep（深度模式，放开工具预算）' if depth == 'deep' else 'fast（简报+工具预算）'}", phase="analyze")
        prompt = build_task_prompt(
            self.prompt_path, date_text, staged_report, work_dir, profile.key, collection,
            aggregate_path=aggregate_path, support=support, stats=stats,
            shard_files=shard_files or None, depth=depth,
        )
        attempt_errors = []
        active_log_path = log_path
        active_stderr_path = stderr_path
        proc = None
        attempt = 0
        model_name = None

        for attempt, model_name in enumerate(models, start=1):
            check_cancelled(cancel_event)
            staged_report.unlink(missing_ok=True)
            last_message.unlink(missing_ok=True)
            active_log_path = log_path if attempt == 1 else log_path.with_name(
                f"{log_path.stem}.fallback-{attempt}{log_path.suffix}"
            )
            active_stderr_path = stderr_path if attempt == 1 else stderr_path.with_name(
                f"{stderr_path.stem}.fallback-{attempt}{stderr_path.suffix}"
            )
            active_log_path.parent.mkdir(parents=True, exist_ok=True)
            active_stderr_path.parent.mkdir(parents=True, exist_ok=True)

            provider_args = [] if use_local_codex else model_provider_args(model_config, model_name)
            # 分析阶段硬禁网：模型只读服务侧采集的事实，子命令也无法联网。
            permission_args = analysis_sandbox_args()
            if on_event:
                if use_local_codex:
                    on_event("启动本机 codex exec")
                else:
                    prefix = "主模型" if attempt == 1 else f"备用模型 {attempt - 1}"
                    on_event(f"{prefix}：{model_name}，启动 codex exec")

            cmd = [
                self.codex_bin, "exec", "--json",
                *provider_args,
                *permission_args,
                "--skip-git-repo-check",
                "-C", str(work_dir),
                "--add-dir", str(self.report_dir),
                "--output-last-message", str(last_message),
                "-",
            ]
            if on_event:
                on_event("启动命令:" + " ".join(cmd)[:500])

            stderr_lines = []
            try:
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", cwd=str(work_dir), env=child_env,
                )
                if on_event:
                    on_event(f"codex exec 进程已启动 (PID {proc.pid})，写入提示词")

                def write_stdin(current_proc=proc):
                    try:
                        current_proc.stdin.write(prompt)
                        current_proc.stdin.flush()
                    except Exception as exc:
                        if on_event:
                            on_event(f"写入提示词失败:{exc}", source="stderr")
                    finally:
                        if current_proc.stdin:
                            current_proc.stdin.close()

                threading.Thread(target=write_stdin, daemon=True).start()

                def read_stderr(current_proc=proc, current_path=active_stderr_path):
                    with current_path.open("w", encoding="utf-8") as stderr_file:
                        for line in current_proc.stderr or []:
                            stderr_file.write(line)
                            stderr_file.flush()
                            text = line.strip()
                            if not text:
                                continue
                            stderr_lines.append(line)
                            if on_event:
                                on_event(f"CLI:{text[:240]}", source="stderr")

                stderr_thread = threading.Thread(target=read_stderr, daemon=True)
                stderr_thread.start()

                def read_stdout(current_proc=proc, current_path=active_log_path):
                    with current_path.open("w", encoding="utf-8") as log_file:
                        for line in current_proc.stdout or []:
                            log_file.write(line)
                            log_file.flush()
                            if not on_event:
                                continue
                            try:
                                activity = codex_activity(json.loads(line))
                                if activity:
                                    on_event(activity)
                            except Exception:
                                continue

                stdout_thread = threading.Thread(target=read_stdout, daemon=True)
                stdout_thread.start()
                started_at = time.monotonic()

                while proc.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        terminate_process_tree(proc)
                        proc.wait(timeout=10)
                        raise JobCancelled("用户已终止任务")
                    if time.monotonic() - started_at > self.timeout:
                        terminate_process_tree(proc)
                        proc.wait()
                        detail = "".join(stderr_lines).strip()
                        suffix = f"，最后 CLI 输出:{detail[-500:]}" if detail else "，stdout/stderr 均无输出"
                        raise RuntimeError(f"codex exec 超时({self.timeout} 秒)，已终止进程{suffix}")
                    time.sleep(0.2)
                stdout_thread.join(timeout=2)
                stderr_thread.join(timeout=2)
                check_cancelled(cancel_event)

                if proc.returncode != 0:
                    detail = "".join(stderr_lines).strip() or "codex exec 失败"
                    raise RuntimeError(f"codex exec 退出码 {proc.returncode}: {detail[-2000:]}")

                if not staged_report.exists():
                    candidates = sorted(
                        work_dir.rglob(report_path.name),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    if candidates:
                        candidate = candidates[0]
                        staged_report.parent.mkdir(parents=True, exist_ok=True)
                        if candidate != staged_report:
                            shutil.move(str(candidate), str(staged_report))
                        if on_event:
                            on_event(f"已恢复临时报告:{candidate} -> {staged_report}")
                if not staged_report.exists():
                    raise RuntimeError("Codex 未写出目标报告文件")

                check_cancelled(cancel_event)
                if on_event:
                    on_event("分析完成，正在校验并发布报告", phase="publish")
                publish_report(staged_report, report_path, profile.key)
                if on_event and not use_local_codex:
                    on_event(f"模型 {model_name} 执行成功")
                break
            except JobCancelled:
                raise
            except Exception as exc:
                check_cancelled(cancel_event)
                label = "本机 Codex CLI" if use_local_codex else str(model_name)
                attempt_errors.append(f"{label}: {exc}")
                if attempt >= len(models):
                    raise RuntimeError("所有可用模型均执行失败：" + " | ".join(attempt_errors)) from exc
                if on_event:
                    on_event(
                        f"模型 {model_name} 执行失败，切换下一个备用模型：{str(exc)[:300]}",
                        source="stderr",
                    )
        else:
            raise RuntimeError("所有可用模型均执行失败")

        tokens = total_tokens_from_log(active_log_path) + shard_tokens
        last_message.unlink(missing_ok=True)
        return {
            "exit_code": proc.returncode,
            "report_path": str(report_path),
            "session_id": f"market-{date_text}-{int(datetime.now().timestamp())}",
            "tokens": tokens,
            "log_path": str(active_log_path),
            "stderr_path": str(active_stderr_path),
            "model": "local-codex-default" if use_local_codex else model_name,
            "model_attempts": attempt,
            "collection": collection,
            "l1_reused": reused,
            "aggregate_path": str(aggregate_path) if aggregate_path else "",
            "support_status": support.get("status"),
            "support_digest_path": support.get("digest_path", ""),
            "stats_dir": stats["dir"] if stats else "",
            "analysis_mode": analysis_mode,
            "analysis_depth": depth,
            "shard_dir": shard_dir,
            "shard_files": [item["path"] for item in shard_files],
            "shard_logs": shard_logs,
            "shard_tokens": shard_tokens,
        }

class MockMarketRunner(BaseMarketRunner):
    """测试执行器：直接生成结构合规的示例报告。"""

    def __init__(self, report_dir=None):
        self.report_dir = pathlib.Path(report_dir or REPORT_DIR)

    def run(self, job, on_event=None):
        profile = get_profile(job.get("profile"))
        date_text = job.get("date") or datetime.now().strftime("%Y-%m")
        self.report_dir.mkdir(parents=True, exist_ok=True)
        path = self.report_dir / f"{profile.report_prefix}_{date_text}.md"
        work_dir = self.report_dir / "work" / date_text / profile.key / "output"
        work_dir.mkdir(parents=True, exist_ok=True)
        staged_path = work_dir / path.name
        if on_event:
            on_event("生成 mock 市场报告")
        staged_path.write_text("""---
title: 番茄市场风向示例报告
date: 2026-08
profile: mock
collection_status: mock
sources:
  - https://www.fanqiehub.com/
  - https://www.fanqiehub.com/wordcloud
---

> **数据来源声明**：本报告 L1 事实来自平台官方榜单采集；L2/L3 数据来自第三方榜单/聚合，存在不可信风险、权重较低，仅用于补充解释与交叉验证，不参与 L1 结论。

# 番茄小说热点风向示例报告

## 核心结论
近期热点集中在都市轻奇、职场逆袭、年代生活三条主线，读者更偏好快节奏与强情绪反馈。

## 热门题材
- 都市轻奇
- 职场逆袭
- 年代生活

## 上升最快作品解析
《示例黑马书名》：书名采用“身份反差 + 核心能力 + 即时冲突”结构；题材偏都市轻奇，主角是被低估的普通从业者，核心钩子是第一章公开打脸与能力曝光。可迁移点是让书名直接承诺爽点，并在前三章完成一次完整验证。

## 读者情绪
读者期待可验证的成长目标，讨厌无意义冲突与拖更感。近期的评论区情绪显示，读者对“身份反差、专业能力、日常烟火气”更敏感；如果前三章没有给出可期待的利益冲突或关系压力，弃书风险会明显上升。

## 选题建议
优先设计三章内可见的爽点闭环，标题与简介保留明确身份反差。建议用“人物目标—外部阻力—即时反馈”组织开篇，同时保留一条长期悬念；题材标签不要堆砌，只保留最能代表冲突来源和情绪爽点的三到五个标签。

## 风险提示
同题材供给增多，需避免模板化开头。若只模仿词云而缺少人物动机，报告可能被算法误判为重复内容；选题前应检查同类爆款的差异化卖点，并在写作时持续验证读者留存信号。示例报告仅用于测试闭环，不应替代正式调研。

## 情绪热度
短篇口径关注委屈、压抑、反击与释然等情绪链条；示例只验证结构，不代表真实市场事实。

## 题材热点
短篇示例以家庭矛盾和关系反转作为测试标签，正式报告必须回到采集事实核验。

## 开篇与反转
开篇三行需要建立异常、损失或关系压力，反转必须重写人物关系，而不是只补充信息。

## 下次复扫
在七天内复扫榜单，核对同一题材是否持续出现；没有官方完读率时只记录代理信号和数据缺口。
""", encoding="utf-8")
        publish_report(staged_path, path, profile.key)
        log_path = pathlib.Path(job.get("log_path") or path.with_suffix(".mock.jsonl"))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.touch()
        stderr_path = pathlib.Path(job.get("stderr_path") or log_path.with_name("stderr.log"))
        stderr_path.parent.mkdir(parents=True, exist_ok=True)
        stderr_path.touch()
        return {
            "exit_code": 0,
            "report_path": str(path),
            "session_id": "mock-market",
            "tokens": 1000,
            "log_path": str(log_path),
            "stderr_path": str(stderr_path),
        }
