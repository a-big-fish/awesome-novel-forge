"""实现阶段的可机读声明；未完成阶段不能显示为已可用。"""

from __future__ import annotations

CURRENT_PHASE = "MVP_ACCEPTED"

PHASES = [
    {"id": "P0", "title": "固定基座与发布器幂等", "state": "complete"},
    {"id": "P1", "title": "无市场依赖的开书建议与共创", "state": "complete"},
    {"id": "P2", "title": "三章一批真实写作与有界继续", "state": "complete"},
    {"id": "P3", "title": "20,000 字发布资料与封面提示词", "state": "complete"},
    {"id": "P4", "title": "完本模式、平台自动封面开书与前10章", "state": "complete"},
    {"id": "P5", "title": "真实平台作者端十章验收", "state": "complete"},
]

FEATURE_STATE = {
    "books.create": "P1",
    "proposal.create": "P1",
    "proposal.confirm": "P1",
    "writing.start": "P2",
    "continue.grant": "P2",
    "review.decide": "P2",
    "release_profile.generate": "P3",
    "release_profile.confirm": "P3",
    "platform.open_book": "P4",
    "platform.publish": "P4",
    "platform.verify_author_read": "P4",
    "documents.edit": "local",
    "review.revise": "local",
    "review.global": "local",
    "supervisor.auto_continue": "local",
    "publisher.setup": "local",
    "observability.logs": "local",
    "market.integrate": "later",
    "market.workbench": "local",
    "settings.publisher_assembly": "local",
}
