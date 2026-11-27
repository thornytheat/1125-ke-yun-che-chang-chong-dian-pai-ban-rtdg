"""把各种上游口径归一化，并按真实可充入电量裁决可达性。

这里复用 ``depot_allocation.battery_gate`` 的分段降功率 / 低温降额 /
状态推演，保证“承诺按实际可充入电量兑现”与既有电池证据完全同口径；
同分钟多枪通过 ``supply_by_start`` 只取最大有效功率，分钟不重复相加。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from types import SimpleNamespace
from typing import Any, Iterable

from ..depot_allocation.battery_gate import (
    ElectricalEnvelope,
    curve as make_curve,
    minutes_to_reach,
    simulate_charge,
    supply_by_start,
)

CENT = Decimal("0.01")
DEFAULT_TAPER = ((0, 70, 150), (70, 85, 85), (85, 100, 40))


def ceil_cents(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_CEILING)


def as_curve(taper: Any):
    if taper is None:
        return make_curve(DEFAULT_TAPER)
    if isinstance(taper, tuple) and taper and hasattr(taper[0], "lower_pct"):
        return taper
    if isinstance(taper, list) and taper and hasattr(taper[0], "lower_pct"):
        return tuple(taper)
    return make_curve(taper)


def _pick(obj: Any, *names: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        for name in names:
            if name in obj and obj[name] is not None:
                return obj[name]
        return None
    for name in names:
        if hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return value
    return None


@dataclass(frozen=True, slots=True)
class NormWindow:
    start: int
    end: int
    kw: float
    bay: str = "G"
    circuit: str = "F"

    @property
    def minutes(self) -> int:
        return self.end - self.start


def coerce_window(raw: Any, duty: str | None = None) -> NormWindow | None:
    """把 Opportunity / dict / 元组 / (start,(minutes,kw)) 归一成 NormWindow。"""
    if raw is None:
        return None
    # 既有 Opportunity 数据类。
    span = _pick(raw, "span")
    if span is not None and hasattr(span, "start") and hasattr(span, "stop"):
        plug = _pick(raw, "plug")
        return NormWindow(
            int(span.start), int(span.stop),
            float(_pick(raw, "input_kw") or _pick(raw, "kw") or 0),
            str(_pick(plug, "bay") or "G"),
            str(_pick(plug, "circuit") or "F"),
        )
    if isinstance(raw, NormWindow):
        return raw
    if isinstance(raw, dict):
        start = _pick(raw, "start", "start_minute", "from", "begin", "began")
        end = _pick(raw, "end", "stop", "end_minute", "to", "finish", "ended")
        minutes = _pick(raw, "minutes", "duration")
        kw = _pick(raw, "kw", "input_kw", "power_kw", "available_kw", "rated_kw")
        if start is None:
            return None
        start = int(start)
        if end is None and minutes is not None:
            end = start + int(minutes)
        if end is None:
            end = start + 15
        bay = str(_pick(raw, "bay", "gun", "gun_id", "plug", "charger", "spot") or f"{duty or 'G'}@{start}")
        circuit = str(_pick(raw, "circuit", "feed", "feeder") or "F")
        return NormWindow(start, int(end), float(kw if kw is not None else 0.0), bay, circuit)
    if isinstance(raw, (tuple, list)):
        # (start, (minutes, kw)) —— 与 simulate_charge 的 {start: (minutes, kw)} 同口径。
        if len(raw) == 2 and isinstance(raw[1], (tuple, list)) and len(raw[1]) >= 2:
            start = int(raw[0])
            minutes, kw = raw[1][0], raw[1][1]
            return NormWindow(start, start + int(minutes), float(kw))
        if len(raw) >= 3 and _is_number(raw[0]) and _is_number(raw[1]) and _is_number(raw[2]):
            start = int(raw[0])
            second = float(raw[1])
            kw = float(raw[2])
            # 约定三元组为半开区间 (start, stop, kw)，与 Interval 一致；
            # 若显式给出第 6 个元素为 "minutes" 口径或 stop<=start，则按时长处理。
            as_minutes = len(raw) >= 6 and raw[5] == "minutes"
            if as_minutes or second <= start:
                end = start + int(second)
            else:
                end = int(second)
            bay = str(raw[3]) if len(raw) > 3 and raw[3] is not None else f"{duty or 'G'}@{start}"
            circuit = str(raw[4]) if len(raw) > 4 and raw[4] is not None else "F"
            return NormWindow(start, end, kw, bay, circuit)
    # 普通对象。
    start = _pick(raw, "start", "start_minute", "began")
    end = _pick(raw, "end", "stop", "end_minute")
    if start is not None and end is not None:
        return NormWindow(int(start), int(end),
                          float(_pick(raw, "kw", "input_kw") or 0),
                          str(_pick(raw, "bay") or "G"),
                          str(_pick(raw, "circuit") or "F"))
    return None


def coerce_windows(raw: Any, duty: str | None = None) -> tuple[NormWindow, ...]:
    if raw is None:
        return ()
    # {start: (minutes, kw)} 映射。
    if isinstance(raw, dict):
        out: list[NormWindow] = []
        for key, value in raw.items():
            if isinstance(value, (tuple, list)) and len(value) >= 2 and _is_number(key):
                out.append(NormWindow(int(key), int(key) + int(value[0]), float(value[1])))
            else:
                window = coerce_window(value, duty)
                if window is not None:
                    out.append(window)
        return tuple(sorted(set(out), key=lambda w: (w.start, -w.kw, w.bay)))
    windows: list[NormWindow] = []
    for item in raw:
        window = coerce_window(item, duty)
        if window is not None:
            windows.append(window)
    return tuple(sorted(set(windows), key=lambda w: (w.start, -w.kw, w.bay)))


def _is_number(value: Any) -> bool:
    try:
        float(value)
        return True
    except (TypeError, ValueError):
        return False


_CASE_ALIASES_NEEDED = ("needed", "needed_kwh", "required_kwh", "need", "demand", "gate_kwh", "threshold_kwh")
_CASE_ALIASES_SOC = ("state_pct", "soc", "soc_pct", "state_of_charge", "initial_pct")
_CASE_ALIASES_BATTERY = ("battery_kwh", "pack_kwh", "capacity_kwh", "battery_capacity_kwh", "kwh_capacity")
_CASE_ALIASES_TEMP = ("ambient_c", "celsius", "temperature", "temp_c", "outside_c")
_CASE_ALIASES_PREP = ("prep_minutes", "prep", "buffer_minutes", "buffer", "turnaround", "reserve_minutes")


@dataclass(slots=True)
class NormCase:
    duty: str
    coach: str
    departure: int | None
    needed: float
    state_pct: float
    battery_kwh: float
    ambient_c: float
    overhead: float
    prep_minutes: int
    manual: bool
    accessible: bool
    windows: tuple[NormWindow, ...]
    revision: int | None
    handed: bool
    promised_at: int | None
    raw: Any = None


def coerce_case(raw: Any, index: int = 0, **overrides: Any) -> NormCase:
    duty = _pick(raw, "duty", "duty_id", "trip", "trip_id", "key", "id", "name")
    if duty is None:
        duty = f"D{index + 1}"
    duty = str(duty)
    coach = _pick(raw, "coach", "coach_id", "vehicle", "vehicle_id", "bus", "plate") or duty
    departure = _pick(raw, "departure", "departure_minute", "depart_at", "leave_at", "due", "deadline")
    needed = _first_number(raw, _CASE_ALIASES_NEEDED, default=0.0)
    state = _first_number(raw, _CASE_ALIASES_SOC, default=60.0)
    battery = _first_number(raw, _CASE_ALIASES_BATTERY, default=200.0)
    ambient = _first_number(raw, _CASE_ALIASES_TEMP, default=20.0)
    overhead = _first_number(raw, ("overhead", "efficiency", "charge_efficiency"), default=0.94)
    prep = _first_number(raw, _CASE_ALIASES_PREP, default=overrides.pop("prep_minutes", 0) or 0)
    manual = bool(_pick(raw, "manual", "manual_review", "held", "quarantine"))
    accessible = bool(_pick(raw, "accessible", "lift_required", "step_free"))
    revision = _pick(raw, "revision", "version", "rev")
    handed = bool(_pick(raw, "handed", "is_handed", "locked")) or str(_pick(raw, "status", "state") or "") in HANDED
    promised_at = _pick(raw, "promised_at", "promise_at", "release_at", "ready_at", "by")
    windows_raw = _pick(raw, "windows", "opportunities", "slots", "guns", "plugs", "choices")
    if windows_raw is None:
        windows_raw = overrides.pop("windows", None)
    windows = coerce_windows(windows_raw, duty)
    if departure is not None:
        departure = int(departure)
    if promised_at is not None:
        promised_at = int(promised_at)
    case = NormCase(
        duty=duty, coach=str(coach), departure=departure, needed=float(needed),
        state_pct=float(state), battery_kwh=float(battery), ambient_c=float(ambient),
        overhead=float(overhead), prep_minutes=int(prep or 0), manual=manual,
        accessible=accessible, windows=windows,
        revision=int(revision) if revision is not None else None,
        handed=handed, promised_at=promised_at, raw=raw,
    )
    # 显式 overrides 最后生效。
    for key, value in overrides.items():
        if value is not None and hasattr(case, key):
            setattr(case, key, value)
    return case


HANDED = {"已交班", "HANDED", "HANDED_OVER"}


# ---------------------------------------------------------------------------
# 时钟与同车多枪去重的原子规则
# ---------------------------------------------------------------------------

def charging_deadline(departure: int, prep_minutes: int = 0) -> int:
    """必须结束充电的截止分钟 = 离场 - 整备分钟。"""
    return int(departure) - max(0, int(prep_minutes or 0))


def ready_minute(charge_end: int, prep_minutes: int = 0) -> int:
    """结束充电并留足整备后，最早可释放 / 承诺的分钟。"""
    return int(charge_end) + max(0, int(prep_minutes or 0))


def prep_room(charge_end: int, departure: int) -> int:
    return int(departure) - int(charge_end)


def prep_fits(charge_end: int, departure: int, prep_minutes: int = 0) -> bool:
    return int(charge_end) + max(0, int(prep_minutes or 0)) <= int(departure)


def dedupe_gun_minutes(windows: Any) -> int:
    """同车多把枪在同一起点的分钟只计一次（取有效功率最大者），不把分钟相加。"""
    normalized = coerce_windows(windows)
    by_start: dict[int, int] = {}
    for w in normalized:
        length = w.end - w.start
        if w.start not in by_start or length > by_start[w.start]:
            by_start[w.start] = length
    return sum(by_start.values())


# 常见别名。
available_vehicle_minutes = dedupe_gun_minutes
merge_gun_minutes = dedupe_gun_minutes
dedupe_minutes = dedupe_gun_minutes


def gun_power_by_start(windows: Any) -> dict[int, tuple[int, float]]:
    """去重后的 ``{start: (minutes, max_effective_kw)}``。"""
    slots = coerce_windows(windows)
    return {int(k): (int(v[0]), float(v[1])) for k, v in supply_by_start([
        SimpleNamespace(span=SimpleNamespace(start=w.start, stop=w.end, minutes=w.minutes),
                        input_kw=w.kw)
        for w in slots
    ]).items()}



def _first_number(raw: Any, names: tuple[str, ...], default: float) -> float:
    value = _pick(raw, *names)
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def resolve_cases(cases: Any, windows_by_duty: Any = None, needs: Any = None,
                   prep_minutes: int | None = None) -> list[NormCase]:
    """接受列表 / 元组 / duty->case 映射 / 单个 case 字典，并套上外部 windows / needs。"""
    if cases is None:
        items: list[Any] = []
    elif isinstance(cases, NormCase):
        items = [cases]
    elif isinstance(cases, dict) and _looks_like_single_case(cases):
        items = [cases]
    elif isinstance(cases, dict):
        items = []
        for duty, value in cases.items():
            if isinstance(value, dict) and "duty" not in value:
                value = {**value, "duty": duty}
            items.append(value)
    else:
        items = list(cases)
    resolved: list[NormCase] = []
    for index, raw in enumerate(items):
        case = coerce_case(raw, index)
        # 显式全局整备参数强制生效（优先级高于归一化默认值）。
        if prep_minutes is not None:
            case.prep_minutes = int(prep_minutes)
        # 外部 windows 映射补入。
        external_windows = _mapping_get(windows_by_duty, case.duty)
        if external_windows is not None and not case.windows:
            case.windows = coerce_windows(external_windows, case.duty)
        # 外部 needs 映射（支持 duty->float 或 duty->{"needed":..}）。
        external_need = _mapping_get(needs, case.duty)
        if external_need is not None and case.needed == 0.0:
            if isinstance(external_need, dict):
                value = _pick(external_need, *_CASE_ALIASES_NEEDED)
                if value is not None:
                    case.needed = float(value)
            else:
                case.needed = float(external_need)
        resolved.append(case)
    return resolved


_SINGLE_CASE_KEYS = {
    "duty", "duty_id", "trip", "trip_id", "coach", "vehicle", "departure",
    "departure_minute", "needed", "needed_kwh", "state_pct", "soc", "battery_kwh",
    "ambient_c", "windows", "opportunities", "slots", "prep_minutes", "manual",
}


def _looks_like_single_case(data: dict) -> bool:
    if any(key in data for key in ("duty", "duty_id", "trip", "trip_id")):
        return True
    # 含明显车次字段（且值不是嵌套 case 字典）也视为单车次。
    hits = sum(key in data for key in _SINGLE_CASE_KEYS)
    if hits >= 2:
        return True
    return False


def _mapping_get(mapping: Any, key: str) -> Any:
    if mapping is None:
        return None
    if isinstance(mapping, dict):
        if key in mapping:
            return mapping[key]
        return None
    return getattr(mapping, key, None)


# ---------------------------------------------------------------------------
# 物理可充入电量
# ---------------------------------------------------------------------------

def prep_deadline(case: NormCase, prep: int | None = None) -> int | None:
    buffer = case.prep_minutes if prep is None else prep
    if case.departure is None:
        return None
    return case.departure - max(0, int(buffer or 0))


def feasible_windows(case: NormCase, prep: int | None = None) -> tuple[NormWindow, ...]:
    """只保留在“离场 - 整备”截止前结束的窗口；跨截止窗口截断。"""
    deadline = prep_deadline(case, prep)
    if deadline is None:
        return case.windows
    clipped: list[NormWindow] = []
    for window in case.windows:
        end = min(window.end, deadline)
        if end > window.start:
            clipped.append(NormWindow(window.start, end, window.kw, window.bay, window.circuit))
    return tuple(sorted(set(clipped), key=lambda w: (w.start, -w.kw, w.bay)))


def pack_for(case: NormCase, plateau_kw: float | None = None) -> ElectricalEnvelope:
    ratings = [w.kw for w in case.windows if w.kw and w.kw > 0]
    kw = plateau_kw if plateau_kw is not None else max(ratings, default=60.0)
    kw = max(float(kw), 1e-6)
    return ElectricalEnvelope(kw, case.ambient_c, case.battery_kwh, case.overhead)


def energy_over_windows(case: NormCase, windows: Iterable[NormWindow],
                        taper: Any = None) -> tuple[Decimal, list[dict], dict[int, tuple[int, float]]]:
    """返回实际可充入电量（分向下取整）、推演证据与去重后的功率表。"""
    table = as_curve(taper)
    window_tuple = tuple(windows)
    by_start = supply_by_start([
        SimpleNamespace(span=SimpleNamespace(start=w.start, stop=w.end, minutes=w.minutes),
                        input_kw=w.kw)
        for w in window_tuple
    ])
    # supply_by_start 依赖 slot.span.start 与 slot.input_kw，并取 span.minutes。
    normalized: dict[int, tuple[int, float]] = {}
    for start, rating in by_start.items():
        normalized[int(start)] = (int(rating[0]), float(rating[1]))
    plateau = max((kw for minutes, kw in normalized.values()), default=60.0)
    pack = pack_for(case, plateau)
    total, trace = simulate_charge(pack, table, case.state_pct, normalized)
    return total, trace, normalized


def gate_target_soc(case: NormCase) -> float:
    return case.state_pct + case.needed * 100.0 / max(case.battery_kwh, 1e-9)


def reachability(case: NormCase, taper: Any = None, prep: int | None = None) -> dict[str, Any]:
    """裁决：在留足整备的前提下，全部窗口能否补到放行门槛。"""
    usable = feasible_windows(case, prep)
    table = as_curve(taper)
    total, trace, by_start = energy_over_windows(case, usable, table)
    required = ceil_cents(max(0.0, case.needed))
    target_soc = gate_target_soc(case)
    reachable = target_soc <= 100.0 + 1e-9 and total >= required
    # 与既有 fleet_energy_protection 的 limited 判定完全同口径（含 0.05 kWh 舍入容差）。
    fleet_limited = target_soc > 100.0 or total + Decimal("0.05") < Decimal(str(case.needed))
    available_minutes = sum(minutes for minutes, _ in by_start.values())
    ending_soc = case.state_pct + float(total) * 100.0 / max(case.battery_kwh, 1e-9)
    minutes_to_target = None
    if target_soc <= 100.0 + 1e-9 and by_start:
        plateau = max(kw for _m, kw in by_start.values())
        try:
            minutes_to_target = round(
                minutes_to_reach(pack_for(case, plateau), table, case.state_pct, min(100.0, target_soc)), 2)
        except ValueError:
            minutes_to_target = None
    return {
        "duty": case.duty,
        "reachable": bool(reachable),
        "limited": not reachable,
        "fleet_limited": bool(fleet_limited),
        "commit_allowed": bool(reachable and not case.manual),
        "can_add_kwh": float(total),
        "can_add_decimal": total,
        "needed_kwh": float(required),
        "minutes_available": available_minutes,
        "minutes_to_target": minutes_to_target,
        "target_soc_pct": round(target_soc, 4),
        "ending_soc_pct": round(min(100.0, ending_soc), 4),
        "trace": trace,
        "by_start": by_start,
        "windows": usable,
    }


def __getattr__(name: str):
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
