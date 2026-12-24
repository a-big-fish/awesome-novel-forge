"""笔阵 MVP 的编排与公共支撑模块。

本包不接管旧 M0 的 `orchestrator.server` / `worker.engine` 演示流程，也不依赖
正在独立演进的市场情报模块。各子模块保持可单独测试，具体边界见
`docs/development/CONVENTIONS.md`。
"""

__all__ = ["__version__"]

__version__ = "0.4.0-dev"
