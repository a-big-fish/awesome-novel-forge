# 个人开发分支

`codex/personal-dev` 是个人日常使用的整合分支，固定维护目录为 `E:\Practice\oh-story-personal-dev`，独立 Git 仓库，不依赖 Codex 临时工作目录。当前基座为官方 v0.13.4（2026-12-20 upstream/main `e3cee31`），并合入以下个人能力：

| 能力 | 来源 | 说明 |
| --- | --- | --- |
| 写作AI风险及雷点总结（review-memory） | `codex/review-memory`（`09b5c1e`） | 审稿/去味把值得以后避开的表达问题（AI 味）与剧情雷点归总到书目录根，写作端按需读取；自 v0.13.3 起 story-review 与 story-deslop 解耦：剧情雷点由审稿收，表达/AI 味类由 story-deslop 收（审稿侧只收作者明确点出的表达类），共用同一份文件与入库规则 |
| 正文段间空行与首行两字缩进 | 原 `fix/paragraph-blank-lines` | 已在 v0.13.2 基座重新落地到写作规则、agent 模板、五端 hook 与短篇交付检查器 |
| 正文分卷识别、存储与旧书迁移 | 已移除 | 不读写 `.story/storage.json`，不自动识别卷目录，不做布局转换 |

用户级 `.claude/skills/`、`.codex/skills/`、`.dsh/skills/` 中的全部 14 个本套件技能（含 `browser-cdp`），均通过 Windows 目录联接指向本目录的 `skills/`。修改本目录后，三处读取同一份文件。

## 写作项目注意

- 正文按官方 v0.13.2 的平铺结构存放：`正文/第001章_章名.md`。原个人分支创建的 `正文/卷1_卷名/` 项目需手工把章节文件移回 `正文/`；本套件不自动识别或迁移，避免在作者书目录里搬动正文。卷纲、分卷表等写作资料不受影响。
- 已有项目里复制部署的规则、脚本和模板，仍需从本目录重新执行 story-setup 部署更新。
- 整篇沿用段间单换行的旧正文仍可交付；新写或改写的段落按段间空一行、段首两个全角空格执行。
- 自 v0.13.2 起，Codex / OpenCode 的 agent 与共享 hook 副本在部署时由 `story-setup` 从模板生成，仓库不再保存这些生成产物；改 agent 模板或 hook 真源后重新部署才会落到项目。

## 后续更新

同步官方主分支：

```powershell
git fetch git@github.com:zenstory-ai/oh-story-claudecode.git main:refs/remotes/upstream/main
git merge upstream/main
```

合入 review-memory 的后续提交：

```powershell
git fetch E:\Practice\oh-story-review-memory codex/review-memory:refs/remotes/review-memory/codex-review-memory
git merge refs/remotes/review-memory/codex-review-memory
```

冲突处理原则：官方运行时与文档结构以 upstream 为准；写作风险总结按 review-memory；正文段落格式按本分支。发布清单的包摘要需用工作流固定版本的工具重算，不能沿用任一方的旧摘要。`origin` 指向个人 GitHub fork，`upstream` 指向官方仓库；`local-features` 仍指向 `E:\Practice\oh-story-volume-chapters`，只用于查旧分卷分支历史，不再合入。

## 最近同步

2026-11-30 以 `codex/review-memory`（官方 v0.13.0 + 写作风险总结）为基座合并，移除正文分卷识别与存储迁移，重新落地正文段间空行与两字缩进。三端技能链接由 oh-story-review-memory 改指本目录。

2026-12-15 合并官方 v0.13.1–v0.13.2（含题材包扩至 62 份、部署期生成 Codex/OpenCode 产物、拆文与写作链路更新），保留写作风险总结与正文段落格式；按上游重构删除仓库内生成的 agent/hook 副本，并重新生成 ZCode 角色。

2026-12-21 合并官方 v0.13.3–v0.13.4（`e3cee31`，含 review/deslop 解耦、长短篇代码与指令拆离、热路径瘦身、17 份题材包升级等）。写作风险总结与正文段落格式按新结构重新落地：审稿两路径继续读 `creative-pitfalls.md`，写作三路径（长篇单章/大修、短篇全流程）登记「带写作风险总结」条件分支；段落规则同步到 `long-writer-rules.md` 等上游新拆分文件。合并前状态备份在 `backup/personal-before-upstream-20261221`。。2026-12-21 将写作AI风险及雷点总结扩展到 story-deslop：creative-pitfalls.md 经 shared-references 共享一份到 story-deslop/references，去味/检测收尾也写同一份书根总结（表达/AI 味类 `A` 编号），与 story-review 的剧情雷点类（`P` 编号）分工

## 本次验证

2026-11-30：`python scripts/lint-repo.py` 通过；`node scripts/check-doc-budget.mjs` 通过；短篇交付契约、五端共享 hook 核心、Codex/ZCode hook 与 OpenCode 模板同步检查通过；Codex 与 ZCode agent 生成结果已提交。本机未安装 WSL，Claude hook 端到端测试无法运行 bash，失败属环境限制，未计入回归结论。

2026-12-15：合并后 `python scripts/lint-repo.py`、`node scripts/check-doc-budget.mjs`、`node scripts/test-delivery-contract.js`、`node --test scripts/test-story-hook-core.mjs`、Codex/ZCode/Antigravity hook 测试、OpenCode 插件测试、ZCode 角色生成一致性通过；Codex/OpenCode/Antigravity 部署期生成器在临时目录产物含新的段落格式。`test-doc-budget.py` 与 `test-shared-assets.py` 在 Windows 上的失败与干净 upstream 仓库一致，属环境/既有问题。

2026-12-21：合并后 `python scripts/lint-repo.py`、`node scripts/check-doc-budget.mjs`、`python scripts/test-shared-references.py`、`node scripts/test-delivery-contract.js`、`node --test scripts/test-story-hook-core.mjs`、`python scripts/test-current-skill-contracts.py`、`python scripts/test-handoff-contracts.py`、`python scripts/test-plugin-packaging.py`、`python scripts/check-plugin-packaging.py` 通过。`test-doc-budget.py`（1 项，临时文件 CRLF 导致小节锚点读不到）与 `test-shared-assets.py`（chmod 在 Windows 无效）的失败与干净 upstream 一致，属环境/既有问题；本机无 WSL，`check-shared-files.sh` 无法执行。
