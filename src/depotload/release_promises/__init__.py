"""可兑现释放承诺（重排入口）。

用法概览
--------
>>> from depotload.release_promises import plan_promises, ReleaseBoard
>>> version = plan_promises(cases, prep=7)
>>> version.ok
True
>>> board = ReleaseBoard().rearrange(cases, prep=7)
>>> board.current_version
1
"""
from __future__ import annotations

from .contracts import (
    BoardCheck,
    BoardVersion,
    CheckCode,
    Commitment,
    CrossCheck,
    Disposition,
    FlexRecord,
    GunEntry,
    HandedPromiseError,
    Issue,
    KeyedRows,
    LedgerEntry,
    Promise,
    PromiseError,
    PromiseState,
    Reconciliation,
    ReleaseCommitment,
    ReleasePromise,
    UnfulfillableGate,
    VersionSwitchError,
)
from .feasibility import (
    energy_over_windows,
    feasible_windows,
    reachability,
    resolve_cases,
)
from .planner import (
    adjudicate,
    build_promises,
    build_release_board,
    earliest_release,
    evaluate_release,
    plan_promises,
    plan_release,
    rearrange,
)
from .reconcile import (
    check_promise_ledger,
    mutual_check,
    reconcile,
    reconcile_board,
    reconcile_promises,
    verify_promises,
)
from .board import (
    Board,
    CommitmentBoard,
    CommitmentLedger,
    Ledger,
    PromiseBoard,
    PromiseLedger,
    ReleaseBoard,
    ReleaseLedger,
    ReleasePromiseBoard,
    reset_board,
    switch_version,
    workbench_board,
)

__all__ = [
    # 契约
    "BoardCheck", "BoardVersion", "CheckCode", "Disposition", "FlexRecord",
    "GunEntry", "Issue", "KeyedRows", "LedgerEntry", "Reconciliation",
    "Promise", "ReleasePromise", "ReleaseCommitment", "Commitment", "PromiseState",
    "PromiseError", "HandedPromiseError", "VersionSwitchError", "UnfulfillableGate",
    # 可行性
    "reachability", "feasible_windows", "energy_over_windows", "resolve_cases",
    "adjudicate", "earliest_release",
    # 计划
    "plan_promises", "build_promises", "create_promises", "evaluate_release",
    "plan_release", "rearrange", "build_release_board",
    # 复核
    "reconcile_promises", "reconcile", "reconcile_board", "verify_promises",
    "cross_check_promises", "mutual_check", "check_promise_ledger",
    # 版本台账
    "ReleaseBoard", "PromiseBoard", "ReleaseLedger", "PromiseLedger",
    "CommitmentBoard", "CommitmentLedger", "ReleasePromiseBoard", "Board", "Ledger",
    "switch_version", "workbench_board", "reset_board",
]

# 延迟导入的额外别名（create_promises / cross_check_promises 在各自模块中存在）。
from .planner import create_promises  # noqa: E402
from .reconcile import cross_check_promises  # noqa: E402


def __getattr__(name: str):  # PEP 562：解析同义命名
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
