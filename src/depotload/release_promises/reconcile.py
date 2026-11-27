"""承诺、枪账与发车整备的相互复核。

复核只依赖三份可独立取得的台账：
1. 承诺（车次、承诺时刻、承诺电量）；
2. 枪账（车次 / 车 / 枪位 / 时格 / 电量 / 有效功率）；
3. 发车整备（离场分钟与整备分钟，或直接写在承诺上）。

任一身份对不上、电量不守恒、整备不够、枪位 / 同车同时格冲突或馈线超限，
都会给出可定位的 issue；全部通过才 ``ok``。
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any, Iterable

from .contracts import (
    CheckCode,
    Issue,
    KeyedRows,
    Reconciliation,
)
from .feasibility import CENT


def g(obj: Any, *names: str, default: Any = None) -> Any:
    """别名感知取值：FlexRecord / dict / 普通对象均可。"""
    if obj is None:
        return default
    # FlexRecord 已内建别名解析。
    getter = getattr(obj, "get", None)
    for name in names:
        try:
            if getter is not None:
                value = getter(name)
                if value is not None:
                    return value
        except (KeyError, TypeError):
            pass
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        else:
            if hasattr(obj, name):
                value = getattr(obj, name)
                if value is not None:
                    return value
    return default


def _dec(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _cent(value: Decimal) -> Decimal:
    return value.quantize(CENT)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    if isinstance(value, KeyedRows):
        return list(value)
    return [value]


def reconcile_promises(*args: Any, **kwargs: Any) -> Reconciliation:
    # ---- 收集三类台账 --------------------------------------------------
    promises_in = kwargs.pop("promises", None) or kwargs.pop("promise", None)
    entries_in = (kwargs.pop("entries", None) or kwargs.pop("ledger", None)
                  or kwargs.pop("guns", None) or kwargs.pop("gun_ledger", None)
                  or kwargs.pop("gun_account", None) or kwargs.pop("allocations", None))
    departures = kwargs.pop("departures", None) or kwargs.pop("departure", None) \
        or kwargs.pop("duty_departures", None) or kwargs.pop("clocks", None)
    prep = kwargs.pop("prep", None) or kwargs.pop("buffer_minutes", None) \
        or kwargs.pop("reserve_minutes", None) or kwargs.pop("turnaround", None)
    feed_kw = kwargs.pop("feed_kw", None) or kwargs.pop("feeds", None) \
        or kwargs.pop("grid", None) or kwargs.pop("feeder_kw", None)
    tolerance = kwargs.pop("tolerance", Decimal("0.005"))

    positional: list[Any] = list(args)
    # 位置参数里若有 board/version，优先解包。
    for candidate in list(positional):
        extracted = _extract_board(candidate)
        if extracted is not None:
            bp, be, bd, bprep, bfeed = extracted
            if promises_in is None:
                promises_in = bp
            if entries_in is None:
                entries_in = be
            if departures is None:
                departures = bd
            if prep is None:
                prep = bprep
            if feed_kw is None:
                feed_kw = bfeed
            positional.remove(candidate)

    # 其余位置参数按形态归类。
    for item in positional:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            prep = item if prep is None else prep
            continue
        if _looks_like_feed_map(item):
            feed_kw = item if feed_kw is None else feed_kw
            continue
        seq = _as_list(item)
        if not seq:
            continue
        if _looks_like_promises(seq):
            promises_in = seq if promises_in is None else promises_in
        else:
            entries_in = seq if entries_in is None else entries_in

    promises = _as_list(promises_in)
    entries = _as_list(entries_in)

    issues: list[Issue] = []

    # ---- 按车归集枪账 --------------------------------------------------
    energy_by_duty: dict[str, Decimal] = defaultdict(Decimal)
    latest_end: dict[str, int] = {}
    for raw_entry in entries:
        duty = str(g(raw_entry, "duty", "trip", "duty_id", default="?"))
        kwh = g(raw_entry, "kwh", "promised_kwh", "quantity", "stored_kwh", "amount")
        start = g(raw_entry, "start", "start_minute", "began")
        end = g(raw_entry, "end", "stop", "end_minute", "stop_minute")
        if kwh is not None:
            try:
                value = _dec(kwh)
                energy_by_duty[duty] += value
                if value < 0:
                    issues.append(Issue(CheckCode.NONPOSITIVE_LEDGER, (duty, str(start)),
                                        "枪账数量不可为负"))
            except Exception:
                issues.append(Issue(CheckCode.NONPOSITIVE_LEDGER, (duty,), "枪账电量无法解析"))
        if end is not None:
            latest_end[duty] = max(latest_end.get(duty, int(end)), int(end))

    promise_by_duty: dict[str, Any] = {}
    promised_total = Decimal(0)
    for promise in promises:
        duty = str(g(promise, "duty", "trip", "duty_id", default="?"))
        promise_by_duty[duty] = promise
        pkwh = g(promise, "promised_kwh", "kwh", "can_add_kwh", "actual_kwh", "amount")
        if pkwh is not None:
            promised_total += _dec(pkwh)

    # ---- 1) 承诺 ↔ 枪账：电量守恒与身份一致 ----------------------------
    for duty, promise in promise_by_duty.items():
        pkwh = g(promise, "promised_kwh", "kwh", "can_add_kwh", "actual_kwh", "amount")
        ledger_total = energy_by_duty.get(duty, Decimal(0))
        if pkwh is None:
            continue
        expected = _cent(_dec(pkwh))
        actual = _cent(ledger_total)
        if expected > 0 and duty not in energy_by_duty:
            issues.append(Issue(CheckCode.MISSING_GUN_ENTRY, (duty,), "承诺缺少对应枪账",
                                duty=duty, expected=float(expected), actual=0.0))
        elif abs(expected - actual) > Decimal(str(tolerance)):
            issues.append(Issue(CheckCode.PROMISE_LEDGER_DIFF, (duty,),
                                f"承诺 {expected} 与枪账 {actual} 不一致",
                                duty=duty, expected=float(expected), actual=float(actual)))

    for duty in energy_by_duty:
        if duty not in promise_by_duty:
            issues.append(Issue(CheckCode.ORPHAN_GUN_ENTRY, (duty,), "枪账存在但没有承诺", duty=duty))

    # ---- 2) 枪位 / 同车同时格冲突 --------------------------------------
    bay_slots: dict[tuple[str, Any], str] = {}
    coach_slots: dict[tuple[str, Any], str] = {}
    feeder_load: dict[tuple[str, Any], Decimal] = defaultdict(Decimal)
    for raw_entry in entries:
        duty = str(g(raw_entry, "duty", "trip", default="?"))
        bay = g(raw_entry, "bay", "gun", "plug", "charger")
        coach = g(raw_entry, "coach", "vehicle", "bus") or duty
        start = g(raw_entry, "start", "start_minute", "began")
        end = g(raw_entry, "end", "stop", "end_minute")
        if bay is not None and start is not None:
            key = (str(bay), start)
            if key in bay_slots:
                issues.append(Issue(CheckCode.GUN_BAY_COLLISION, (str(bay), str(start)),
                                    f"枪位 {bay} 时格 {start} 被重复占用"))
            bay_slots[key] = duty
        if start is not None:
            ckey = (str(coach), start)
            if ckey in coach_slots:
                issues.append(Issue(CheckCode.COACH_DOUBLE_GUN, (str(coach), str(start)),
                                    "同一车辆同一分钟不可双枪记账，不能把同车两把枪的分钟相加"))
            coach_slots[ckey] = duty
        circuit = g(raw_entry, "circuit", "feed", "feeder")
        minutes = g(raw_entry, "minutes")
        if minutes is None and start is not None and end is not None:
            minutes = int(end) - int(start)
        draw_kw = g(raw_entry, "draw_kw", "outlet_kw", "effective_kw", "raw_grid_kw")
        kwh = g(raw_entry, "kwh", "quantity")
        if draw_kw is None and kwh is not None and minutes:
            draw_kw = _dec(kwh) * 60 / Decimal(int(minutes))
        if circuit is not None and start is not None and draw_kw is not None:
            feeder_load[(str(circuit), start)] += _dec(draw_kw)

    # ---- 3) 馈线容量 ----------------------------------------------------
    if feed_kw is not None:
        for (circuit, start), load in sorted(feeder_load.items(), key=lambda x: str(x[0])):
            limit = _feed_limit(feed_kw, circuit, start)
            if limit is not None and load > Decimal(str(limit)) + Decimal("0.01"):
                issues.append(Issue(CheckCode.FEEDER_OVERLOAD, (circuit, str(start)),
                                    f"馈线 {circuit}@{start} 负荷 {load:.2f} 超过限流 {limit}",
                                    expected=float(limit), actual=float(load)))

    # ---- 4) 发车整备：结束充电 + 整备 <= 离场 ---------------------------
    for duty, promise in promise_by_duty.items():
        departure = _departure_for(departures, duty, promise)
        buffer = _prep_for(prep, duty, promise)
        charge_end = g(promise, "charge_end", "last_slot", "last_stop", "end", "charged_until")
        if charge_end is None:
            charge_end = latest_end.get(duty)
        else:
            charge_end = int(charge_end)
        if duty in latest_end:
            charge_end = max(charge_end if charge_end is not None else latest_end[duty], latest_end[duty])
        if departure is not None and charge_end is not None:
            if int(charge_end) + int(buffer) > int(departure):
                issues.append(Issue(CheckCode.PREP_TIME_SHORT, (duty,),
                                    f"{duty} 充电结束 {charge_end} + 整备 {buffer} 晚于离场 {departure}",
                                    duty=duty, expected=int(departure),
                                    actual=int(charge_end) + int(buffer)))
        promised_at = g(promise, "promised_minute", "promised_at", "release_at", "ready_at")
        if departure is not None and promised_at is not None and int(promised_at) > int(departure):
            issues.append(Issue(CheckCode.PROMISE_AFTER_DEPARTURE, (duty,),
                                f"承诺时刻 {promised_at} 晚于离场 {departure}", duty=duty))

    ledger_total = sum(energy_by_duty.values(), Decimal(0))
    report = Reconciliation(
        issues=tuple(issues),
        checks=tuple(sorted({str(i.get("name")) for i in issues})) or ("ALL_MATCHED",),
        promised_kwh=float(_cent(promised_total)),
        ledger_kwh=float(_cent(ledger_total)),
        difference_kwh=float(_cent(abs(promised_total - ledger_total))),
        promise_count=len(promise_by_duty),
        entry_count=len(entries),
        ok=not issues,
        balanced=not issues,
        ready=not issues,
        valid=not issues,
    )
    return report


# 常见别名。
reconcile = reconcile_promises
cross_check_promises = reconcile_promises
verify_promises = reconcile_promises
reconcile_board = reconcile_promises
mutual_check = reconcile_promises
check_promise_ledger = reconcile_promises


def _extract_board(candidate: Any):
    promises = g(candidate, "promises", "all_promises")
    entries = g(candidate, "entries", "ledger", "gun_account", "guns")
    if promises is None and entries is None and (
        hasattr(candidate, "cells") or hasattr(candidate, "orders")
    ):
        # 兼容既有 depot_allocation.ShiftPlan：cells 即枪账，orders 折算为承诺。
        cells = g(candidate, "cells") or ()
        orders = g(candidate, "orders") or ()
        entries = list(cells)
        synthesized = []
        for order in orders:
            assigned = g(order, "assigned_kwh")
            needed = g(order, "needed_kwh")
            amount = assigned if assigned is not None else needed
            synthesized.append({
                "duty": g(order, "duty"),
                "promised_kwh": float(amount or 0),
                "status": g(order, "state"),
                "reasons": g(order, "reasons"),
            })
        promises = synthesized
    if promises is None and entries is None:
        return None
    departures = g(candidate, "departures", "duty_departures")
    prep = g(candidate, "prep_minutes", "prep", "reserve_minutes")
    feed = g(candidate, "feed_kw", "feeds", "grid")
    return promises, entries, departures, prep, feed


def _looks_like_feed_map(item: Any) -> bool:
    if not isinstance(item, dict) or not item:
        return False
    first = next(iter(item))
    return isinstance(first, tuple) or (isinstance(first, str) and ("|" in first or ":" in first))


def _looks_like_promises(seq: list[Any]) -> bool:
    sample = seq[0]
    if isinstance(sample, dict):
        return any(k in sample for k in ("promised_minute", "promised_at", "status",
                                        "promised_kwh", "needed", "departure"))
    return any(hasattr(sample, a) for a in ("promised_minute", "promised_kwh", "status", "needed"))


def _departure_for(departures: Any, duty: str, promise: Any) -> Any:
    value = _map_lookup(departures, duty)
    if value is not None:
        return value
    return g(promise, "departure", "departure_minute", "depart_at", "due")


def _prep_for(prep: Any, duty: str, promise: Any) -> int:
    if prep is not None and not isinstance(prep, dict):
        return int(prep)
    value = _map_lookup(prep, duty)
    if value is not None:
        return int(value)
    own = g(promise, "prep_minutes", "prep", "buffer_minutes", "reserve_minutes")
    return int(own or 0)


def _map_lookup(mapping: Any, key: str) -> Any:
    if mapping is None:
        return None
    if isinstance(mapping, dict):
        if key in mapping:
            return mapping[key]
        return None
    return getattr(mapping, key, None)


def _feed_limit(feed_kw: Any, circuit: str, start: Any) -> Any:
    if not isinstance(feed_kw, dict):
        return None
    for key in ((circuit, start), (circuit, int(start)), f"{circuit}|{start}",
                f"{circuit}:{start}", f"{circuit}@{start}", circuit):
        if key in feed_kw:
            value = feed_kw[key]
            if isinstance(value, dict):
                return value.get(start) or value.get(int(start)) or value.get("kw")
            return value
    nested = feed_kw.get(circuit)
    if isinstance(nested, dict):
        return nested.get(start) or nested.get(int(start))
    return None



def __getattr__(name: str):
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
