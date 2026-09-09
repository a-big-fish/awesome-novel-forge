# 笔阵 · 多 Agent 小说工场

M0 mock MVP:先不接真 Agent,用假 runner 打通「写作 → 读者/审稿 → 护栏判定 → 人工审批 → 修订 → 自动归档」的最小闭环。

## 已实现

- SQLite 状态库:`books / workflows / tasks / task_events / feedbacks / reviews / approvals / canon_versions / chapters`
- 批工作流状态机:`idle → drafting → feedback → waiting_approval / revision → done`
- 可配置参数:每批章节数、男/女读者数、审稿人风格、循环上限、预算、单价、自动通过分
- MockRunner:从 `fixtures/` 拷贝产物,模拟任务耗时、token 成本与产物路径
- 三护栏:审稿红牌、循环轮数、预算熔断
- 反馈合并:读者评分按男频/女频聚合,矛盾意见原样并列
- 作品工作区 git 版本化:通过/人工通过后自动 commit
- 静态 UI Demo:`demo/index.html`

## 快速运行

```powershell
cd E:\novels\multi-agent-novel-creator
python -m unittest discover -s tests -v
python scripts\demo_m0.py
```

 Demo 会建立《雾锁长河》示例工作区,执行一批 mock 流水线:
第一轮触发红牌并停下,模拟人工驳回后进入第二轮,读者均分达标自动通过。

## 默认配置

见 `defaults.json`。每本书可用工作区内 `book.json` 覆盖。

## 下一步

- M1:把 `MockRunner` 换成 `CodexRunner`,接入真实 `codex exec`
- M2:补 FastAPI + SSE,把 `demo/index.html` 接到 SQLite 真数据
- M3:调研与 epub 拆书工作流

## UI(接入 mock 流程)

```powershell
cd E:\novels\multi-agent-novel-creator
python -m orchestrator.server
```

打开 <http://127.0.0.1:8642>。

- 仪表盘读取 `db/ui-demo.db`
- 工作进程页展示任务与事件时间线
- 审批页读取工作区生成的稿件 / 反馈包 / 摘要
- “重置演示”会重建一份停在人工审批门的 mock 流程
- 审批按钮会驱动 MockRunner 继续执行状态机

API:

- `GET /api/state`
- `POST /api/approvals/{id}/decision`
- `GET /api/demo/reset`
