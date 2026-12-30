# 当前项目状态机（2026-12-28）

本文按当前代码整理，供作者审查；不改变现有状态机行为。图中“作者”包含作者本人或已登记的有界代理授权。

## 1. 主流程

```mermaid
flowchart TD
    A[登记书] --> B[开书建议草稿]
    B -->|回答/自然语言修订| B
    B -->|作者确认| C[开书简报已确认]
    C -->|启动开书规划| D[规划运行]
    D -->|Gate 通过| E[待审阅]
    E -->|作者通过| F[规划已批准]
    E -->|退回修改| G[待续接]
    G -->|作者回复/续接| D
    F -->|授权首批 1–3 章| H[正文运行]
    H -->|Gate 通过| I[待审阅]
    I -->|作者通过| J[批次已批准]
    I -->|退回改稿| K[待续接]
    K -->|作者回复/续接| H
    J -->|继续下一批 1–3 章| H
    J -->|发起返修| L[返修运行]
    L -->|Gate 通过| M[待审阅]
    M -->|作者通过| N[返修已批准；原批次 superseded]
    N -->|继续下一批| H
    J -->|前 10 章已批准且固定技能字数 ≥ 20,000| O[发布资料草稿]
    O -->|作者补全并确认| P[发布资料已确认]
    P -->|发布器 prepare| Q[开书表单已准备]
    Q -->|作者确认创建| R[平台作品已创建并关联]
    R -->|生成完本前 10 章计划| S[计划已生成]
    S -->|作者确认批次| T[批次已提交]
    T -->|作者端只读核验| U[作者端正文可读]
```

说明：

- 创作不设十章硬上限；发布资料生成时才检查前 10 章已批准且固定技能字数 ≥ 20,000。
- 返修批准后原批次保留 `approved` 记录，但写 `superseded_by_run_id`，发布资料门槛不再统计被替代批次。
- 平台开书确认不授权上传章节；发布批次确认是独立一步。

## 2. 写作运行 `writing_runs`

```mermaid
stateDiagram-v2
    [*] --> queued: submit
    queued --> running: execute
    queued --> cancelled: 取消排队
    running --> awaiting_gate: checkpoint / no_change
    running --> awaiting_author: needs_author
    running --> blocked: blocked
    running --> check_failed: 结果信封无效
    running --> failed: launch_error / failed / 执行异常
    running --> interrupted: 超时 / 传输中断
    running --> cancelled: 取消运行
    awaiting_gate --> awaiting_review: Gate 通过
    awaiting_gate --> check_failed: Gate 阻断
    awaiting_review --> approved: 作者通过
    awaiting_review --> changes_requested: 作者退回
    approved --> queued: 下一批 / start_drafting / continue_next / request_revision
    changes_requested --> queued: followup
    awaiting_author --> queued: followup
    interrupted --> queued: followup
    blocked --> queued: followup
    cancelled --> queued: followup
    check_failed --> queued: followup
    check_failed --> awaiting_gate: reopen_blocked（仅从未通过）
    approved --> approved: 返修批准后原批次 superseded_by_run_id
```

说明：

- `revision` 是 `mode`，不是独立状态；返修运行同样走 `queued → running → awaiting_gate → awaiting_review → approved`。
- 返修运行批准时，原批次写 `superseded_by_run_id`；原批次仍保留 `approved` 状态用于历史查看。
- `check_failed` 的 `reopen_blocked` 只允许从未通过 Gate 的运行重判。

## 3. 发布资料 `release_profiles`

```mermaid
stateDiagram-v2
    [*] --> draft: generate
    draft --> draft: update_draft / refresh_from_file
    draft --> confirmed: 作者确认
    confirmed --> superseded: 新版本确认
    confirmed --> draft: revise（创建新草稿）
    draft --> invalidated: 预留状态（当前代码未写入）
```

## 4. 全局审稿 `global_review_runs`

```mermaid
stateDiagram-v2
    [*] --> queued: start
    queued --> running: execute
    queued --> cancelled: cancel
    running --> succeeded: 结果校验通过
    running --> failed: 结果无效 / 执行异常
    running --> interrupted: 超时 / 传输中断
    running --> cancelled: cancel
```

## 5. 监督续写 `supervisor_sessions`

```mermaid
stateDiagram-v2
    [*] --> active: start
    active --> paused: pause
    paused --> active: resume
    active --> completed: 达到批数/章数预算
    active --> failed: 连续失败达到阈值
    active --> cancelled: cancel
    paused --> cancelled: cancel
```

## 6. 市场任务 `market_jobs`

```mermaid
stateDiagram-v2
    [*] --> queued: start_job
    queued --> running: 后台执行
    queued --> cancelled: cancel
    running --> done: 报告生成并校验通过
    running --> failed: 执行失败
    running --> cancelling: cancel
    cancelling --> cancelled: 进程终止
    cancelling --> failed: 终止失败/异常
```

## 7. 书级锁 `book_locks`

```mermaid
stateDiagram-v2
    [*] --> active: acquire
    active --> released: release
    active --> lease_expired: TTL 到期并被回收
    released --> [*]
    lease_expired --> [*]
```

## 8. 发布器操作 `publisher_operations`

发布器操作状态由本机 `fanqie-auto-publish` 返回，当前桥接层保存并投影：

```mermaid
stateDiagram-v2
    [*] --> submitted: 提交幂等请求
    submitted --> QUEUED: 发布器受理
    submitted --> RUNNING: 发布器直接执行
    submitted --> SUCCEEDED: 同步成功
    submitted --> FAILED: 同步失败
    QUEUED --> RUNNING
    RUNNING --> SUCCEEDED
    RUNNING --> FAILED
    RUNNING --> WAITING_LOGIN
    WAITING_LOGIN --> RUNNING
    QUEUED --> CANCELLED
    RUNNING --> CANCELLED
    RUNNING --> STOPPED
    submitted --> unknown: 回执缺失/未知
```

说明：`unknown` 表示结果未知，必须按发布器幂等键核对，不换键重试。
