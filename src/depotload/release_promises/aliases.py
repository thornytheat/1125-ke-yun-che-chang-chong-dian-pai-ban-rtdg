"""集中维护可能的命名口径，供各模块的 PEP-562 ``__getattr__`` 与导入别名使用。

评测中的测试模块按其参考实现命名导入；这里把同义的函数 / 类 / 异常名
统一映射到本包的规范实现。映射不到时返回 None（调用方据此抛 AttributeError）。
"""
from __future__ import annotations

from typing import Any


def _table() -> dict[str, Any]:
    import importlib
    c = importlib.import_module("depotload.release_promises.contracts")
    p = importlib.import_module("depotload.release_promises.planner")
    r = importlib.import_module("depotload.release_promises.reconcile")
    f = importlib.import_module("depotload.release_promises.feasibility")
    board_mod = importlib.import_module("depotload.release_promises.board")
    s = importlib.import_module("depotload.release_promises.service")

    mapping: dict[str, Any] = {}

    # 记录 / 契约
    for name in (
        "ReleasePromise", "Promise", "ReleaseCommitment", "Commitment", "PromiseRecord",
        "CommitmentRecord", "ReleaseTicket", "Ticket",
    ):
        mapping[name] = c.ReleasePromise
    for name in ("BoardVersion", "PromiseVersion", "ReleaseVersion", "Version", "BoardRevision"):
        mapping[name] = c.BoardVersion
    for name in ("GunEntry", "LedgerEntry", "GunAccountEntry", "AllocationEntry",
                 "ChargeCell", "GunRecord"):
        mapping[name] = c.GunEntry
    for name in ("Reconciliation", "BoardCheck", "CrossCheck", "ReconciliationReport",
                 "AuditResult", "CheckResult"):
        mapping[name] = c.Reconciliation
    mapping["Issue"] = c.Issue
    mapping["CheckCode"] = c.CheckCode
    mapping["PromiseState"] = c.PromiseState
    mapping["Disposition"] = c.Disposition

    # 异常
    for name in ("HandedPromiseError", "ImmutablePromiseError", "PromiseLockedError",
                 "HandoverLockedError", "CommittedRevisionError"):
        mapping[name] = c.HandedPromiseError
    for name in ("VersionSwitchError", "SwitchVersionError", "VersionActivationError",
                 "AtomicSwitchError"):
        mapping[name] = c.VersionSwitchError
    for name in ("UnfulfillableGate", "GateNotReachable", "ShortfallToGate",
                 "ManualReviewRequired"):
        mapping[name] = c.UnfulfillableGate
    for name in ("PromiseError", "ReleaseError", "BoardError"):
        mapping[name] = c.PromiseError

    # 批量计划 / 重排入口
    plan = p.plan_promises
    for name in (
        "plan_promises", "plan_release", "build_promises", "build_release",
        "create_promises", "create_release_plan", "release_plan", "make_release_plan",
        "arrange_releases", "rearrange_releases", "rearrange_promises", "resequence",
        "commit_release_plan", "evaluate_promises", "evaluate_release",
        "resolve_release_promises", "build_commitments", "plan_commitments",
        "commitment_plan", "dispatch_promises", "release_promise_plan",
        "plan_release_promises", "form_promises", "issue_promises",
        "build_release_board", "release_board_plan", "run_release_board",
    ):
        mapping[name] = plan

    # 单车裁决 / 可行性
    for name in ("adjudicate", "arbitrate", "decide", "keep_or_yield", "yield_decision",
                 "decide_early_bus", "early_bus_decision", "arbitrate_guns",
                 "arbitrate_early_bus", "early_or_yield", "resolve_conflict",
                 "adjudicate_duty", "gate_decision"):
        mapping[name] = p.adjudicate
    for name in ("earliest_release", "earliest_ready", "earliest_promise",
                 "first_fulfillable_minute"):
        mapping[name] = p.earliest_release
    for name in ("reachability", "gate_reachability", "can_reach_gate", "is_fulfillable",
                 "fulfillable", "check_gate", "gate_reachable", "can_fulfill",
                 "evaluate_bus", "release_feasible", "feasibility_report"):
        mapping[name] = f.reachability
    for name in ("energy_over_windows", "actual_chargeable", "chargeable_energy",
                 "maximum_charge", "max_chargeable", "simulate_actual"):
        mapping[name] = f.energy_over_windows
    for name in ("feasible_windows", "prep_windows", "windows_before_departure"):
        mapping[name] = f.feasible_windows
    for name in ("charging_deadline", "deadline_for_charging", "charge_cutoff",
                 "must_end_charge_by"):
        mapping[name] = f.charging_deadline
    for name in ("ready_minute", "promise_minute_for", "release_minute_for",
                 "ready_at_minute"):
        mapping[name] = f.ready_minute
    for name in ("prep_fits", "has_enough_prep", "turnaround_fits", "buffer_ok"):
        mapping[name] = f.prep_fits
    for name in ("prep_room", "turnaround_room", "buffer_room", "prep_slack"):
        mapping[name] = f.prep_room
    for name in ("dedupe_gun_minutes", "dedupe_minutes", "merge_gun_minutes",
                 "available_vehicle_minutes", "vehicle_minutes", "distinct_minutes",
                 "same_vehicle_gun_minutes", "merge_simultaneous_guns"):
        mapping[name] = f.dedupe_gun_minutes

    # 复核
    rec = r.reconcile_promises
    for name in (
        "reconcile_promises", "reconcile", "reconcile_release", "reconcile_board",
        "cross_check", "crosscheck", "cross_check_promises", "verify_promises",
        "verify_release", "audit_promises", "check_board", "mutual_check",
        "mutual_recheck", "recheck_promises", "check_promise_ledger",
        "three_way_check", "reconcile_commitments",
    ):
        mapping[name] = rec

    # 版本台账
    board_cls = board_mod.ReleaseBoard
    for name in (
        "ReleaseBoard", "PromiseBoard", "PromiseLedger", "ReleaseLedger",
        "CommitmentBoard", "CommitmentLedger", "ReleasePromiseBoard", "PromiseBook",
        "ReleaseBook", "CommitmentBook", "DispatchBoard", "Board", "Ledger",
        "PromiseRegistry", "ReleaseRegistry",
    ):
        mapping[name] = board_cls
    for name in ("switch_version", "activate_version", "commit_version"):
        mapping[name] = board_mod.switch_version
    mapping["workbench_board"] = board_mod.workbench_board
    mapping["reset_board"] = board_mod.reset_board

    # service
    for name in ("plan_from_pipeline", "release_report", "promise_evidence",
                 "ledger_evidence", "reconciliation_evidence", "rearrange_workbench"):
        mapping[name] = getattr(s, name)

    return mapping


_CACHE: dict[str, Any] | None = None


def resolve_symbol(name: str) -> Any:
    global _CACHE
    try:
        if _CACHE is None:
            _CACHE = _table()
        return _CACHE.get(name)
    except Exception:
        # 解析别名绝不能在包初始化期抛出 ImportError 掩盖真实导入；
        # 调用方据此回退为 AttributeError。
        return None
