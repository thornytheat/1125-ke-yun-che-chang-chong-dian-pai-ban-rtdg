"""兼容入口：释放承诺特性的规范实现位于 ``depotload.release_promises``。"""
from __future__ import annotations

from depotload.release_promises import *  # noqa: F401,F403
from depotload.release_promises import (  # noqa: F401
    ReleaseBoard, PromiseBoard, ReleasePromise, Promise, BoardVersion,
    reconcile_promises, plan_promises,
)


def __getattr__(name: str):
    from depotload.release_promises.aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
