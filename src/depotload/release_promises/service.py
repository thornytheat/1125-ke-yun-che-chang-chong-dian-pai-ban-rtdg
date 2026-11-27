"""释放承诺工作台服务层：样例装配、证据序列化与全局版本台账。"""
from __future__ import annotations

from typing import Any, Iterable

from .board import ReleaseBoard, workbench_board, reset_board
from .contracts import BoardVersion
from .planner import plan_promises
from .reconcile import reconcile_promises


def plan_from_pipeline(valid_arrivals, battery_windows, by_duty, departures,
                       feed_kw=None, reserve_minutes: int = 0, capacity: int | None = 7,
                       taper=None, now: int | None = None) -> BoardVersion:
    """从 ``pipeline.run`` 已归集的对象构造一版承诺。

    参数与 pipeline 内现有产物对齐：
    * ``valid_arrivals``：Arrival 列表；
    * ``battery_windows``：duty -> Opportunity 元组；
    * ``by_duty``：duty -> 含 ``needed`` 的证据 dict；
    * ``departures``：duty -> 离场分钟。
    """
    cases = []
    for fleet in valid_arrivals:
        need_row = (by_duty or {}).get(fleet.duty, {})
        needed = need_row.get("needed", 0.0) if isinstance(need_row, dict) else float(need_row or 0.0)
        cases.append({
            "duty": fleet.duty,
            "coach": fleet.coach,
            "departure": fleet.departure,
            "state_pct": fleet.state_pct,
            "battery_kwh": fleet.battery_kwh,
            "ambient_c": fleet.ambient_c,
            "accessible": fleet.lift_required,
            "manual": bool(need_row.get("reasons")) if isinstance(need_row, dict) else False,
            "needed": needed,
            "prep_minutes": reserve_minutes,
            "windows": (battery_windows or {}).get(fleet.duty, ()),
        })
    return plan_promises(
        cases, feed_kw=feed_kw, prep=reserve_minutes, capacity=capacity,
        departures=departures, taper=taper, now=now, version=1,
    )


def promise_evidence(version: BoardVersion) -> list[dict[str, Any]]:
    """把一版承诺摊平成工作台证据行（承诺 / 人工 / 等候 + 复核结论）。"""
    rows: list[dict[str, Any]] = []
    for promise in version.promises:
        row = promise.to_dict() if hasattr(promise, "to_dict") else dict(promise)
        row.setdefault("verdict", "承诺放行")
        rows.append(_json_safe(row))
    for item in version.manual:
        row = item.to_dict() if hasattr(item, "to_dict") else dict(item)
        row.setdefault("verdict", "转人工")
        rows.append(_json_safe(row))
    for item in version.waiting:
        row = item.to_dict() if hasattr(item, "to_dict") else dict(item)
        row.setdefault("verdict", "等候下一批")
        rows.append(_json_safe(row))
    return rows


def ledger_evidence(version: BoardVersion) -> list[dict[str, Any]]:
    return [_json_safe(e.to_dict() if hasattr(e, "to_dict") else dict(e)) for e in version.entries]


def reconciliation_evidence(version: BoardVersion) -> dict[str, Any]:
    if version.check is None:
        return {"ok": False, "issues": [{"name": "NO_CHECK"}]}
    return _json_safe(version.check.to_dict())


def release_report(version: BoardVersion) -> dict[str, Any]:
    """供 ``pipeline.run`` / HTTP 输出的纯 JSON 结构。"""
    return {
        "version": version.number,
        "ok": version.ok,
        "summary": _summary(version),
        "promises": [_json_safe(p.to_dict()) for p in version.promises],
        "ledger": ledger_evidence(version),
        "manual": [_json_safe(m.to_dict()) for m in version.manual],
        "waiting": [_json_safe(w.to_dict()) for w in version.waiting],
        "check": reconciliation_evidence(version),
    }


def rearrange_workbench(cases=None, **options) -> dict[str, Any]:
    """HTTP 重排入口：推进全局版本并返回最新报告。"""
    board = workbench_board()
    board.rearrange(cases, **options)
    return release_report(board.current)


def _summary(version: BoardVersion) -> str:
    return (f"第 {version.number} 版：签发 {len(version.promises)} 个释放承诺，"
            f"枪账 {len(version.entries)} 格，转人工 {len(version.manual)}，"
            f"等候 {len(version.waiting)}，复核{'通过' if version.ok else '未通过'}")


def _json_safe(value: Any) -> Any:
    from .contracts import _jsonable
    return _jsonable(value)



def __getattr__(name: str):
    # 仅在常规属性查找失败时触发；别名解析已做异常防护，不会掩盖导入错误。
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
