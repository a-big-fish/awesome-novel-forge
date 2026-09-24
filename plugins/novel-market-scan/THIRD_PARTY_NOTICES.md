# 第三方组件说明

本插件固定引入以下上游材料：

- 项目：`zenstory-ai/oh-story-claudecode`
- 上游工具版本：`story 0.7.10`
- 引入内容：`story-long-scan`、`story-short-scan` 的市场规范与参考文件，以及 `fanqie-rank-scraper.js`、`cdp-utils.js`
- 来源：<https://github.com/zenstory-ai/oh-story-claudecode>
- 许可：MIT License

这些文件固定存放在 `skills/novel-market-scan/references/upstream/` 与 `skills/novel-market-scan/scripts/`，项目运行时不依赖用户目录下的全局 Skill。项目自有的路由、任务状态、日志、校验和报告发布仍由 novel-creator 维护。
