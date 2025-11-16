from __future__ import annotations

from .core import app, main

# Register commands
# 通过导入子模块触发 Typer 子命令的注册；保持顺序利于逻辑分组
from . import general  # noqa: F401
from . import history  # noqa: F401
from . import branching  # noqa: F401
from . import index_ops  # noqa: F401
from . import commit_cmd  # noqa: F401

__all__ = ["app", "main"]
