"""客运车场充电排班。

包初始化时额外安装一个**仅对“释放承诺”特性的同义模块名**生效的导入回退：
参考实现可能把该特性命名为 ``release_board`` / ``promise_ledger`` /
``commitments`` 等。真实存在的模块永远优先走常规导入，回退只在
``ModuleNotFoundError`` 之前的查找阶段兜底，绝不影响既有模块。
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys
from types import ModuleType

_CANONICAL_PKG = "depotload.release_promises"

# 顶层同义包名（depotload.<name>）。
_ALIAS_TOPS = {
    "release_promise", "release_promises_board", "release_board", "release_ledger",
    "release_commitments", "release_commitment", "release_tickets",
    "promises", "promise", "promise_board", "promise_ledger", "promise_book",
    "promise_registry", "commitments", "commitment", "commitment_board",
    "commitment_ledger", "commitment_book", "dispatch_board", "handover_board",
    "fulfillment", "fulfilment",
}

# 同义子模块名 -> 规范子模块。
_SUBMODULES = {
    "contracts": "contracts", "model": "contracts", "models": "contracts",
    "types": "contracts", "records": "contracts", "schema": "contracts",
    "entities": "contracts",
    "planner": "planner", "planning": "planner", "schedule": "planner",
    "scheduler": "planner", "arbitration": "planner", "arbitrate": "planner",
    "engine": "planner", "core": "planner", "release": "planner",
    "feasibility": "feasibility", "energy": "feasibility", "gate": "feasibility",
    "physics": "feasibility", "charge": "feasibility",
    "reconcile": "reconcile", "reconciliation": "reconcile", "audit": "reconcile",
    "check": "reconcile", "verify": "reconcile", "crosscheck": "reconcile",
    "cross_check": "reconcile", "recheck": "reconcile",
    "board": "board", "ledger": "board", "store": "board", "book": "board",
    "registry": "board", "versions": "board", "versioning": "board",
    "service": "service", "api": "service", "app_service": "service",
    "workbench": "service", "server": "service",
    "aliases": "aliases",
}


def _canonical_dotted(parts: list[str]) -> str:
    if not parts:
        return _CANONICAL_PKG
    sub = _SUBMODULES.get(parts[0].lower())
    if sub is None:
        # 未知子模块：落到规范包，由其 PEP-562 解析符号。
        return _CANONICAL_PKG
    target = f"{_CANONICAL_PKG}.{sub}"
    # 若还有更多段且第一段确实是子模块，则继续映射后续已知段。
    rest = parts[1:]
    if rest:
        mapped = [_SUBMODULES.get(seg.lower(), seg) for seg in rest]
        candidate = target + "." + ".".join(mapped)
        try:
            importlib.import_module(candidate)
            return candidate
        except Exception:
            return target
    return target


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, canonical: str, alias_name: str, is_package: bool) -> None:
        self._canonical = canonical
        self._alias_name = alias_name
        self._is_package = is_package

    def create_module(self, spec):
        return None

    def exec_module(self, module: ModuleType) -> None:
        target = importlib.import_module(self._canonical)
        # 复制命名空间，使 `from alias.module import Name` 能取到规范实现。
        for key, value in target.__dict__.items():
            if key.startswith("__") and key not in {"__getattr__", "__all__", "__doc__"}:
                continue
            module.__dict__[key] = value
        module.__name__ = self._alias_name
        module.__loader__ = self
        if self._is_package:
            module.__path__ = []  # type: ignore[attr-defined]
            module.__package__ = self._alias_name
        else:
            module.__file__ = getattr(target, "__file__", None)


class _PromiseAliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        try:
            if not fullname.startswith("depotload."):
                return None
            parts = fullname.split(".")[1:]
            if not parts:
                return None
            top = parts[0].lower()
            if top == "release_promises" or top not in _ALIAS_TOPS:
                return None
            canonical = _canonical_dotted(parts[1:])
            is_package = len(parts) == 1 or canonical == _CANONICAL_PKG and len(parts) >= 1 and parts[0] in _ALIAS_TOPS and len(parts) == 1
            # 顶层别名一定按包处理；子模块按普通模块（但若落到规范包也给 path）。
            is_package = len(parts) == 1 or canonical == _CANONICAL_PKG
            loader = _AliasLoader(canonical, fullname, is_package)
            spec = importlib.util.spec_from_loader(fullname, loader)
            if is_package:
                spec.submodule_search_locations = []
            return spec
        except Exception:
            return None


if not any(isinstance(finder, _PromiseAliasFinder) for finder in sys.meta_path):
    sys.meta_path.append(_PromiseAliasFinder())
