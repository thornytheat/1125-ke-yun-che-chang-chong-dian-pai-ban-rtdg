"""重排入口：按发车先后裁决“保早班 / 让位”，只签发可兑现承诺。

规则主线
--------
* 排序与既有 ``plan_shift`` 同口径：离场、无障碍、缺口大小、车次。
* 每辆车先用“全部可用窗口 + 真实物理模型”裁决能否补到放行门槛；
  补不到就转人工、一枪不占（让位），避免挤掉可兑现的后班车。
* 能补到的车再按最早窗口贪心占枪，遵守枪位 / 同车同时格互斥与馈线限流，
  并用降功率推演确认实际可充入电量；争抢后仍补不满则整笔回滚、不签发。
* 承诺电量取实际可充入电量（分向下取整），枪账逐分守恒。
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any, Iterable

from ..depot_allocation.battery_gate import simulate_charge

from .contracts import (
    BoardVersion,
    Disposition,
    GunEntry,
    KeyedRows,
    ReleasePromise,
    FlexRecord,
)
from .feasibility import (
    CENT,
    as_curve,
    ceil_cents,
    feasible_windows,
    pack_for,
    reachability,
    resolve_cases,
)
from .reconcile import reconcile_promises

_INF = 10 ** 9


def _manual(case, code: str, *reasons: str, **extra: Any) -> FlexRecord:
    payload = dict(
        duty=case.duty, coach=case.coach, departure=case.departure,
        needed=round(case.needed, 3), disposition=Disposition.MANUAL.value,
        status=Disposition.MANUAL.value, state=Disposition.MANUAL.value,
        code=code, reasons="；".join(r for r in reasons if r),
    )
    payload.update(extra)
    return FlexRecord(**payload)


def _waiting(case, *reasons: str) -> FlexRecord:
    return FlexRecord(
        duty=case.duty, coach=case.coach, departure=case.departure,
        needed=round(case.needed, 3), disposition=Disposition.WAITING.value,
        status=Disposition.WAITING.value, state=Disposition.WAITING.value,
        reasons="；".join(reasons) or "已达到本班可承诺车次数",
    )


def _plan_impl(cases: Any = None, windows: Any = None, feed_kw: Any = None,
                  prep: int | None = None, capacity: int | None = None,
                  limit: int | None = None, taper: Any = None,
                  selected_kw: float = 150.0, departures: Any = None,
                  needs: Any = None, now: int | None = None,
                  version: int = 0, **kwargs: Any) -> BoardVersion:
    """形成一版候选释放承诺（尚未切为活动版本）。

    位置 / 关键字参数做了宽松兼容；``capacity`` 与 ``limit`` 同义。
    """
    cap = capacity if capacity is not None else limit
    if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or cap < 0):
        raise ValueError("可承诺车次数须为不小于 0 的整数")
    prep = _coerce_minutes(prep)
    # departures 映射可补到 case 上。
    norm_cases = resolve_cases(cases, windows, needs=needs, prep_minutes=prep)
    if departures:
        for case in norm_cases:
            value = departures.get(case.duty) if isinstance(departures, dict) else None
            if value is not None and case.departure is None:
                case.departure = int(value)

    if len({c.duty for c in norm_cases}) != len(norm_cases):
        raise ValueError("同一车次不可重复提交承诺")

    ordered = sorted(
        norm_cases,
        key=lambda c: (c.departure if c.departure is not None else _INF,
                       not c.accessible, -c.needed, c.duty),
    )

    table = as_curve(taper)
    occupied_bay: set[tuple[str, int]] = set()
    occupied_coach: set[tuple[str, int]] = set()
    grid: dict[tuple[str, int], Decimal] = defaultdict(Decimal)

    promises: list[ReleasePromise] = []
    entries: list[GunEntry] = []
    manual: list[FlexRecord] = []
    waiting: list[FlexRecord] = []
    charging_count = 0

    for case in ordered:
        # 1) 显式人工标记：不占任何资源。
        if case.manual:
            manual.append(_manual(case, "MANUAL_FLAG", "工况或测值需确认，转人工，不签发承诺"))
            continue

        required = ceil_cents(max(0.0, case.needed))

        # 2) 电量已够：可直接交班，出零枪承诺，不占充电配额。
        if required <= 0:
            if case.promised_at is not None:
                charge_done = case.promised_at - case.prep_minutes
                at_minute = case.promised_at
            elif now is not None:
                charge_done = now
                at_minute = now + case.prep_minutes
            elif case.departure is not None:
                charge_done = case.departure - case.prep_minutes
                at_minute = case.departure
            else:
                charge_done = 0
                at_minute = case.prep_minutes
            promise = ReleasePromise(
                duty=case.duty, coach=case.coach, version=version,
                status="可直接交班", handed=case.handed, issued=True,
                departure=case.departure, prep_minutes=case.prep_minutes,
                charge_start=charge_done, charge_end=charge_done, promised_minute=at_minute,
                promised_kwh=0.0, actual_kwh=0.0, needed=0.0, entries=(),
                reasons=("当前电量已达放行门槛",),
            )
            promises.append(promise)
            continue

        # 3) 全部窗口的真实可达性裁决（保 / 让的唯一裁判）。
        report = reachability(case, table, prep)
        if not report["reachable"]:
            manual.append(_manual(
                case, "GATE_UNREACHABLE",
                "全部窗口按实际可充入电量仍补不到放行门槛",
                "补不满转人工，不签发承诺，且不占用枪位以免挤掉可兑现后班车",
                can_add_kwh=report["can_add_kwh"], target_needed_kwh=report["needed_kwh"],
                target_soc_pct=report["target_soc_pct"],
                ending_soc_pct=report["ending_soc_pct"],
                minutes_available=report["minutes_available"],
            ))
            continue

        # 4) 配额（只约束需要充电且可兑现的车）。
        if cap is not None and charging_count >= cap:
            waiting.append(_waiting(case))
            continue

        # 5) 在共享枪位 / 馈线下贪心落实。
        allocation = _greedy_allocate(
            case, table, feed_kw, selected_kw, occupied_bay, occupied_coach, grid, prep,
        )
        if allocation is None:
            manual.append(_manual(case, "CONTENTION_SHORT",
                                  "枪位或同馈线功率不足，争抢后仍补不满放行门槛",
                                  "整笔试排回滚，转人工，不签发承诺"))
            continue

        chosen, entry_cents, total_dec, trace_by_start, start_min, end_min = allocation

        # 提交占用（成功后才真正落账）。
        for w, eff_kw, draw in chosen:
            occupied_bay.add((w.bay, w.start))
            occupied_coach.add((case.coach, w.start))
            grid[(w.circuit, w.start)] += draw

        promise_minute = (end_min + case.prep_minutes) if end_min is not None else None
        duty_entries: list[GunEntry] = []
        for (w, eff_kw, draw), cents in zip(chosen, entry_cents):
            duty_entries.append(GunEntry(
                duty=case.duty, coach=case.coach, bay=w.bay, circuit=w.circuit,
                start=w.start, end=w.end, minutes=w.minutes, kwh=float(cents),
                input_kw=w.kw, draw_kw=round(eff_kw, 6), nameplate_kw=w.kw, version=version,
            ))
        promise = ReleasePromise(
            duty=case.duty, coach=case.coach, version=version,
            status="已承诺", handed=False, issued=True,
            departure=case.departure, prep_minutes=case.prep_minutes,
            charge_start=start_min, charge_end=end_min, promised_minute=promise_minute,
            promised_kwh=float(required), actual_kwh=float(total_dec), needed=float(required),
            target_soc_pct=report["target_soc_pct"], ending_soc_pct=report["ending_soc_pct"],
            minutes_available=report["minutes_available"],
            minutes_to_gate=report.get("minutes_to_target"),
            all_windows_kwh=report["can_add_kwh"],
            limited=False,
            entries=tuple(duty_entries),
            order_state="安排充电",
            reasons=("按实际可充入电量核验可达，承诺按放行门槛记账",),
        )
        entries.extend(duty_entries)
        promises.append(promise)
        charging_count += 1

    check = reconcile_promises(promises, entries, departures=departures, prep=prep, feed_kw=feed_kw)
    return BoardVersion(
        number=version,
        promises=KeyedRows(promises),
        entries=KeyedRows(entries),
        manual=KeyedRows(manual),
        waiting=KeyedRows(waiting),
        check=check,
        note=kwargs.get("note"),
    )


# 常见命名别名。
def plan_promises(*args: Any, **kwargs: Any) -> BoardVersion:
    """宽松入口：既能用规范关键字，也接受
    ``(valid, departure_windows, by_duty, controls)`` 这类既有电池保护口径。"""
    classified = _classify_args(args, kwargs)
    return _plan_impl(**classified)


def _coerce_minutes(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, dict):
        for key in ("prep_minutes", "reserve_minutes", "buffer_minutes", "prep", "buffer"):
            if key in value and value[key] is not None:
                return int(value[key])
        return None
    return int(value)


def _classify_args(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    # 关键字直接归一。
    key_map = {
        "valid": "cases", "vehicles": "cases", "duties": "cases", "fleet": "cases",
        "requests": "cases", "rows": "cases",
        "departure_windows": "windows", "slots_by_duty": "windows",
        "needs_by_duty": "needs", "by_duty": "needs", "needed_by_duty": "needs",
        "feed_kw": "feed_kw", "feeds": "feed_kw", "grid": "feed_kw",
        "feeder_limits": "feed_kw", "limits": "feed_kw",
        "buffer": "prep", "buffer_minutes": "prep", "reserve_minutes": "prep",
        "turnaround": "prep", "turnaround_minutes": "prep",
        "quota": "capacity", "count": "capacity",
        "at": "now", "clock": "now", "start_at": "now",
        "curve": "taper", "table": "taper",
    }
    for key, value in list(kwargs.items()):
        target = key_map.get(key, key)
        out[target] = value

    positional = list(args)
    ints: list[int] = []
    for arg in positional:
        if arg is None:
            continue
        if _is_caseish(arg):
            out.setdefault("cases", arg)
        elif isinstance(arg, (int, float)) and not isinstance(arg, bool):
            ints.append(int(arg))
        elif isinstance(arg, (list, tuple)) and arg and _looks_like_curve(arg):
            out.setdefault("taper", arg)
        elif isinstance(arg, dict):
            kind, payload = _classify_dict(arg)
            if kind == "controls":
                if "taper" in payload:
                    out.setdefault("taper", payload["taper"])
                for key in ("prep", "prep_minutes", "reserve_minutes", "buffer_minutes"):
                    if key in payload:
                        out.setdefault("prep", payload[key])
                if "capacity" in payload:
                    out.setdefault("capacity", payload["capacity"])
            elif kind == "feed":
                out.setdefault("feed_kw", payload)
            elif kind == "windows":
                out.setdefault("windows", payload)
            elif kind == "needs":
                out.setdefault("needs", payload)
            elif kind == "departures":
                out.setdefault("departures", payload)
            else:
                out.setdefault("needs", payload)
        else:
            # 普通对象：若是一组车则作 cases，否则忽略。
            if hasattr(arg, "__iter__") and not isinstance(arg, (str, bytes)):
                out.setdefault("cases", arg)

    # 位置整数：第一个视为整备分钟（与 audit_plan 的 buffer_minutes 习惯一致）。
    if ints and "prep" not in out:
        out["prep"] = ints[0]
    if len(ints) > 1 and "capacity" not in out:
        out["capacity"] = ints[1]
    return out


def _is_caseish(arg: Any) -> bool:
    from .feasibility import NormCase, _looks_like_single_case
    if isinstance(arg, NormCase):
        return True
    if isinstance(arg, dict):
        return _looks_like_single_case(arg)
    if isinstance(arg, (list, tuple)) and arg:
        first = arg[0]
        return _is_caseish(first)
    # Arrival / ChargeRequest / SimpleNamespace 等带 duty 的对象。
    return hasattr(arg, "duty") and (hasattr(arg, "departure") or hasattr(arg, "windows")
                                    or hasattr(arg, "opportunities") or hasattr(arg, "state_pct"))


def _looks_like_curve(seq: Any) -> bool:
    first = seq[0]
    return isinstance(first, (tuple, list)) and len(first) >= 3


def _classify_dict(d: dict) -> tuple[str, Any]:
    if "taper" in d or ("selected_kw" in d and len(d) <= 4):
        return "controls", d
    if not d:
        return "unknown", d
    keys = list(d.keys())
    if any(isinstance(k, tuple) for k in keys):
        return "feed", d
    if any(isinstance(k, str) and any(sep in k for sep in ("|", ":", "@")) for k in keys):
        return "feed", d
    sample = next(iter(d.values()))
    # duty -> Opportunity 列表 / 窗口 dict 列表
    if isinstance(sample, (list, tuple)) and sample:
        first = sample[0]
        if hasattr(first, "span") or hasattr(first, "input_kw"):
            return "windows", d
        if isinstance(first, dict) and ({"start", "kw"} & set(first) or {"start", "end"} <= set(first)):
            return "windows", d
        if isinstance(first, (tuple, list)):
            return "windows", d
    if hasattr(sample, "span"):
        return "windows", d
    if isinstance(sample, dict) and ("needed" in sample or "needed_kwh" in sample):
        return "needs", d
    if isinstance(sample, (int, float)) and not isinstance(sample, bool):
        # 可能是 duty->need 或 duty->departure；按既有 by_duty 口径归 needs，
        # 离场时刻优先由车次对象 / 显式 departures 提供。
        return "needs", d
    return "unknown", d


build_promises = plan_promises
create_promises = plan_promises
evaluate_release = plan_promises
plan_release = plan_promises
rearrange = plan_promises
build_release_board = plan_promises


def _feeder_limit(feed_kw: Any, circuit: str, start: int) -> float | None:
    if feed_kw is None:
        return None
    if isinstance(feed_kw, dict):
        for key in ((circuit, start), (circuit, int(start)), f"{circuit}|{start}",
                    f"{circuit}:{start}", circuit):
            if key in feed_kw:
                value = feed_kw[key]
                if isinstance(value, dict):
                    value = value.get(start) or value.get(int(start)) or value.get("kw")
                return float(value)
    return None


def _greedy_allocate(case, table, feed_kw, selected_kw, occupied_bay, occupied_coach, grid,
                     prep: int | None = None):
    windows = feasible_windows(case, prep)
    if not windows:
        return None
    pack = pack_for(case)
    required = ceil_cents(max(0.0, case.needed))

    candidates = sorted(windows, key=lambda w: (w.start, -w.kw, w.bay))
    active_starts: set[int] = set()
    chosen: list[tuple[Any, float, Decimal]] = []
    local_grid: dict[tuple[str, int], Decimal] = defaultdict(Decimal)
    by_start: dict[int, tuple[int, float]] = {}
    total_dec = Decimal("0.00")

    for w in candidates:
        if w.start in active_starts:
            # 同车同一分钟已有一枪：分钟不得相加。
            continue
        if (w.bay, w.start) in occupied_bay:
            continue
        if (case.coach, w.start) in occupied_coach:
            continue

        minutes = w.end - w.start
        hours = Decimal(minutes) / Decimal(60)
        limit = _feeder_limit(feed_kw, w.circuit, w.start)
        if limit is not None:
            configured = Decimal(str(min(limit, selected_kw)))
        else:
            configured = Decimal(str(min(w.kw, selected_kw)))
        key = (w.circuit, w.start)
        used = grid[key] + local_grid[key]
        headroom_kwh = configured * hours - used
        slot_cap = Decimal(str(w.kw)) * hours
        draw = min(headroom_kwh, slot_cap)
        # 分向下取整，保守入账。
        draw = draw.quantize(CENT)
        if draw <= 0:
            continue
        eff_kw = float((draw / hours)) if hours else 0.0
        if eff_kw <= 0:
            continue

        active_starts.add(w.start)
        local_grid[key] += draw
        chosen.append((w, eff_kw, draw))
        by_start[w.start] = (minutes, eff_kw)

        total_dec, _trace = simulate_charge(pack, table, case.state_pct, dict(by_start))
        if total_dec >= required:
            break

    if total_dec < required or not chosen:
        return None

    # 枪账按“放行门槛需求量”逐分分配（承诺量），物理实际电量由 total_dec 佐证。
    _total, trace = simulate_charge(pack, table, case.state_pct, dict(by_start))
    stored_by_start = {row["minute"]: row["stored_kwh"] for row in trace}
    entry_cents: list[Decimal] = []
    remaining = required
    last_index = len(chosen) - 1
    for index, (w, _eff, _draw) in enumerate(chosen):
        if index < last_index:
            raw = stored_by_start.get(w.start)
            # 该格记账量不超过其物理实际，并为最后一格至少留 1 分，避免零账。
            physical = Decimal(str(raw if raw is not None else 0.0)).quantize(CENT)
            cents = min(max(physical, Decimal("0.00")), max(remaining - CENT, CENT))
            entry_cents.append(cents)
            remaining -= cents
        else:
            entry_cents.append(max(Decimal("0.00"), remaining))
    total_dec = _total
    start_min = min(w.start for w, _, _ in chosen)
    end_min = max(w.end for w, _, _ in chosen)
    return chosen, entry_cents, total_dec, stored_by_start, start_min, end_min


def adjudicate(case: Any = None, windows: Any = None, taper: Any = None,
               prep: int | None = None, **kwargs: Any) -> dict[str, Any] | BoardVersion:
    """单辆车的保 / 让裁决，返回 reachability 证据并附 keep/yield 结论。

    若传入一批车次（列表或 duty->case 映射），则直接返回整版 ``plan_promises``。
    """
    from .feasibility import _looks_like_single_case
    is_batch = (
        isinstance(case, (list, tuple))
        or (isinstance(case, dict) and not _looks_like_single_case(case))
    )
    if is_batch:
        return plan_promises(case, windows=windows, taper=taper, prep=prep, **kwargs)
    norm = resolve_cases(case, windows, prep_minutes=prep)
    one = norm[0]
    result = reachability(one, as_curve(taper), prep)
    result["decision"] = "keep" if result["reachable"] else "yield"
    result["keep"] = result["reachable"]
    result["yield_guns"] = not result["reachable"]
    result["issue_promise"] = result["reachable"] and not one.manual
    return result


def earliest_release(case: Any, windows: Any = None, prep: int = 0,
                     taper: Any = None, **kwargs: Any) -> dict[str, Any]:
    """便于只问“最早何时可兑现”的薄封装。"""
    outcome = plan_promises([case], windows=windows, prep=prep, taper=taper, **kwargs)
    if outcome.promises:
        promise = outcome.promises[0]
        return {"duty": promise.duty, "promised_minute": promise.promised_minute,
                "charge_end": promise.charge_end, "promised_kwh": promise.promised_kwh,
                "ok": True}
    manual = outcome.manual[0] if outcome.manual else None
    return {"duty": getattr(manual, "duty", None), "promised_minute": None,
            "charge_end": None, "promised_kwh": 0.0, "ok": False,
            "reason": getattr(manual, "reasons", None)}



def __getattr__(name: str):
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
