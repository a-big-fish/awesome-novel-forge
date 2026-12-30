# 拆书导入、设定修改与发布资料全文适配（设计草案，待作者审查）

本文只做方案与状态机设计，不改变当前代码行为。当前已实现的是：`设定与大纲` 版本化编辑、影响提示、写作运行 bundle 绑定、发布资料草稿/确认；尚未实现拆书长任务、设定修改后的全文复核状态、发布资料变更后的全文适配任务。

## 1. 拆书 / 导入已有书籍

### 1.1 现有能力

- 固定技能 `vendor/oh-story-personal-dev/skills/story-import/`：把已有小说逆向解析为可续写工程，内部复用 `story-long-analyze` / `story-short-analyze`。
- `story-long-analyze` / `story-short-analyze`：长篇/短篇拆文，产出 `拆文报告.md`、`概要.md`、`快速预览.md`、`文风.md`、章节摘要、剧情/角色/设定等。
- 本机工具：`E:\novels\tool\TomatoNovelDownloader-Win64-v2.4.13.exe`（Windows GUI 下载器）。

### 1.2 建议边界

- 不自动操作下载器的登录/验证码/平台账号；只提供“打开下载工具”和“导入已下载文件/文件夹”。
- 导入源：用户手动选择 TXT/EPUB/文件夹，或下载器输出目录；复制到 `拆文库/{书名}/原文/`，保留来源与哈希。
- 拆书任务使用固定技能只读副本，不修改 `vendor/`；不把拆书原文/专有设定直接复制进开书建议，只引用抽象机制与来源哈希。
- 拆书结果可作为开书建议的可选参考（类似现状分析参考），必须标注来源、范围、哈希；作者不选则为空。

### 1.3 建议状态机

```mermaid
stateDiagram-v2
    [*] --> queued: 导入源并创建任务
    queued --> running: 启动 Codex 拆书
    queued --> cancelled: 取消
    running --> paused: 作者暂停/预算暂停
    paused --> running: 继续（同会话或从检查点）
    running --> needs_author: 需要作者确认卷界/篇幅/残稿
    needs_author --> running: 作者回答
    running --> completed: 拆书产物校验通过
    running --> interrupted: 超时/流断开/进程退出
    interrupted --> running: 从 _progress.md / 导入记录续跑
    running --> failed: 不可恢复错误
    running --> cancelled: 取消
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

### 1.4 长任务保活与预算

- 任务表建议：`deconstruction_jobs`（id、book/source、kind=import/analyze、status、phase、session_id、tokens、budget_tokens、budget_seconds、last_event_at、heartbeat_at、checkpoint_path、error、created_at/started_at/finished_at）。
- 保活检测：进程存活 + JSONL 最后事件时间 + 心跳；超过阈值无事件标记 `interrupted`，不假装完成。
- 续跑：优先同 session 显式 resume；失败则从 `_progress.md` / `导入记录.md` 检查点重启，不重复覆盖已有摘要。
- 预算：最大 token/时长/批次数；达到预算暂停并提示作者，不无限自动循环。
- 取消：终止进程树；保留已落盘产物与检查点。

### 1.5 待作者确认

1. 拆书是“只分析”（`story-long-analyze`）还是“导入成可续写工程”（`story-import`）？两者产物和耗时不同。
2. 是否允许把外部参考书拆文结果用于开书建议？如何标注来源与避免复制原文？
3. 拆书任务放在哪个导航入口：独立“拆书/导入”还是“市场风向”下的子模块？
4. 单次拆书预算（token/时长）与是否允许后台长时间运行。

## 2. 设定/大纲/人物卡随时修改与全文审核

### 2.1 当前已实现

- `设定与大纲` 页面可随时编辑 `设定/**/*.md`、`大纲/**/*.md`，保存/恢复生成不可变版本，支持历史、diff、影响提示。
- 写作运行绑定输入/输出 bundle 摘要；文档变化会使旧审阅失效。

### 2.2 尚未实现

- 修改已通过章节依赖的设定后，没有“哪些已批准章节需要复核”的持久状态。
- 发布资料门槛目前只检查前 10 章 approved，不检查这些章节是否因设定变化而 stale。
- 没有“一轮修改”流程：作者改设定 → 选择受影响章节 → 生成局部返修 → 复核 → 清除 stale。

### 2.3 建议的简单一轮状态机（不做章节重排）

```mermaid
stateDiagram-v2
    [*] --> clean: 章节已批准
    clean --> needs_review: 设定/大纲/人物卡保存且影响该章
    needs_review --> revision_queued: 作者选择受影响批次生成返修
    revision_queued --> awaiting_review: 返修 Gate 通过
    awaiting_review --> clean: 作者通过返修
    awaiting_review --> needs_review: 作者退回
    needs_review --> clean: 作者明确“仅保存设定，不改正文”并确认风险
```

规则建议：

- 只标记受影响章节，不自动改正文；不改变章节顺序/排序。
- `needs_review` 章节不进入发布资料门槛；发布资料生成时明确列出待复核章节。
- 返修仍走现有 `revision` run、Gate、作者审阅；批准后清除对应章节的 `needs_review`。
- 作者可选择“仅保存设定，不改正文”，但必须显式确认风险，且发布资料页继续提示。

### 2.4 待作者确认

1. 设定变化是“只提示”还是“强制阻断发布资料”？
2. 影响范围按人物名/规则/细纲关键词启发式，还是由模型判断？
3. 是否允许作者一键豁免全部 `needs_review`？

## 3. 发布资料变更后的全文适配

### 3.1 当前已实现

- 发布资料草稿可编辑 `book_title`、`protagonist1/2`、`audience`、`reading_tags`、`content_tags`、`synopsis`、`cover_prompt`。
- 已确认版本可 `revise` 生成新草稿；确认新版本时旧确认 superseded。

### 3.2 尚未实现

- 修改主角名/书名/阅读主题/内容情节后，没有扫描全文受影响文件，也没有生成适配任务。
- 没有“确定性改名”与“语义适配”两条路径的区分。

### 3.3 建议状态机

```mermaid
stateDiagram-v2
    [*] --> profile_draft: 编辑发布资料
    profile_draft --> impact_preview: 检测到主角名/书名/主题变化
    impact_preview --> adaptation_queued: 作者确认生成适配
    impact_preview --> profile_draft: 作者取消/只保存资料
    adaptation_queued --> adaptation_running: 启动适配任务
    adaptation_running --> adaptation_review: 产出 diff/新版本
    adaptation_running --> failed: 失败/超时
    adaptation_review --> applied: 作者确认应用
    adaptation_review --> profile_draft: 作者退回
    applied --> profile_draft: 继续确认发布资料
```

建议分两条路径：

- **确定性改名**：主角名/书名等明确字符串替换，先预览受影响文件与 diff，再生成不可变文档版本；不静默覆盖，不自动改已确认发布资料。
- **语义适配**：阅读主题/内容情节等需要模型判断，生成有界适配任务（按批次/预算/检查点），产出 diff 后由作者审阅；不自动通过 Gate、不自动发布。

### 3.4 待作者确认

1. 改名是否只改 `设定/`、`大纲/`、`正文/`、`追踪/`，还是也改发布资料/封面提示词？
2. 旧名字出现在引用、历史记录、已确认版本中时是否保留？
3. 语义适配按“全书一次任务”还是“每 3 章一批”？
4. 适配后是否需要重新 Gate/审阅全部受影响章节，还是只审阅 diff？

## 4. 建议实施顺序

1. 先做拆书/导入的独立任务表与保活/预算/续跑，不碰写作状态机。
2. 再做设定修改后的 `needs_review` 简单一轮状态，接入发布资料门槛。
3. 最后做发布资料变更的 impact preview 与适配任务；确定性改名优先，语义适配后置。
