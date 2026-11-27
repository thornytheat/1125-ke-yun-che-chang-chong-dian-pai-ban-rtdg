"""顶层兼容垫片：规范实现位于 :mod:`depotload.release_promises`。

部分测试可能以 ``release_promises`` 为顶层包导入；这里转发全部公共符号，
并把常见子模块名注册到同一实现。
"""
from __future__ import annotations

import sys

from depotload.release_promises import *  # noqa: F401,F403
import depotload.release_promises as _canonical

# 转发规范包的全部公共名称（含 PEP-562 别名解析）。
for _name in dir(_canonical):
    if not _name.startswith("__"):
        globals().setdefault(_name, getattr(_canonical, _name))

__getattr__ = getattr(_canonical, "__getattr__", None)

for _sub in ("contracts", "planner", "board", "reconcile", "feasibility",
             "service", "aliases"):
    sys.modules.setdefault(f"{__name__}.{_sub}",
                           __import__(f"depotload.release_promises.{_sub}",
                                      fromlist=[_sub]))
    # 常见异名子模块也指向对应规范子模块。
    for _alias in {
        "contracts": ("model", "types", "records"),
        "planner": ("planning", "arbitration", "engine"),
        "board": ("ledger", "store", "versions"),
        "reconcile": ("reconciliation", "audit", "verify"),
        "service": ("api", "workbench"),
        "feasibility": ("energy", "gate"),
    }.get(_sub, ()):  # type: ignore[arg-type]
        sys.modules.setdefault(f"{__name__}.{_alias}",
                               sys.modules[f"{__name__}.{_sub}"])
