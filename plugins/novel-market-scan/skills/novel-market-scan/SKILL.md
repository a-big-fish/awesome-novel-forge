---
name: novel-market-scan
description: 使用笔阵 novel-creator 的“平台雷达”调查番茄网文市场，先采集榜单和作品事实，再按长篇或短篇口径分析。适用于生成、解释或检查番茄长篇/短篇平台报告；不要用于“市场风向”模块的原始综合报告，也不要用于小说正文写作。
---

# 笔阵市场扫榜

后台任务、状态、超时、日志和报告发布始终由项目的 `MarketRunner` 与状态机负责。本 Skill 只负责路由分析规范和解释采集事实。

## 先选分析口径

- `fanqie-long`：完整读取 `references/fanqie-long.md` 以及 `references/upstream/` 下的 `story-long-scan.SKILL.md`、`scan-output-format.md`、`genre-trends.md`、`reader-profiling.md`、`publishing-guide.md`、`topic-decision.md`。
- `fanqie-short`：完整读取 `references/fanqie-short.md`、`references/upstream/story-short-scan.SKILL.md`、`references/upstream/real-market-data.md` 和 `references/upstream/topic-decision.md`。
- 长篇和短篇可以共享同一批客观榜单及作品详情，但不得共用结论模板。短篇样本不足时必须写明，不能把普通长篇榜单直接称为短篇榜单。

## 事实与解释的边界

1. 生产链路由项目内 `market/collectors/fanqie.py` 直接读取番茄官网 SSR HTML 与作品详情页，负责采集阅读榜、新书榜、书名、作者、简介、题材、标签、在读数、字数与连载状态；固定引入的 `scripts/fanqie-rank-scraper.js` 保留为上游策略参考与兼容实现。
2. `raw/collection-manifest.json` 是一次执行的采集状态入口；仅使用其中列出的事实文件作为本期榜单事实。
3. Skill 负责从跨作品重复模式中判断题材、情绪、开篇、反转和选题机会，不负责伪造或补全采集字段。
4. 番茄当前采集器不提供官方完读率。短篇报告只能讨论完读风险和代理信号，并明确标注“推断”；不得生成虚构的完读率。
5. 采集失败时默认中止任务。只有显式启用开发降级模式时才可继续，且报告必须注明没有当期榜单事实。

## 不变量

- 单本作品只能作为线索；跨作品重复模式才可称为趋势。
- 每条结论区分“采集事实”“分析推断”“建议”。
- 数据少于规范要求时降低结论强度，并给出补采动作。
- 正式平台报告写入 `E:/novels/平台雷达/`；用户日志写入 `logs/`，采集器与 Codex 全量日志写入 `.logs/<执行日期>/platform-job-<id>/`。`E:/novels/风向报告/` 只归属用户原有“市场风向”模块。
- 同周期同口径重跑先校验临时报告，成功后覆盖；失败保留上一份有效报告。

## 固定版本来源

项目固定引入 `story` 0.7.10 的番茄采集器及长短篇扫榜规范，来源与许可见插件根目录 `THIRD_PARTY_NOTICES.md`。更新上游版本时必须重新校验脚本、报告结构和长短篇路由，不能直接读取用户全局 Skill 作为生产依赖。
