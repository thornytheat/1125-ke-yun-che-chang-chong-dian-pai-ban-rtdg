"""释放承诺领域契约。

本模块刻意保持宽松的构造与访问方式：值班台的上游台账可能以数据类、
普通对象或字典传入，字段命名也存在不同口径。所有记录同时支持属性、
下标与 ``.get`` 访问，并为常见命名字段提供别名，便于各入口复核同一份账。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from math import isfinite
from typing import Any, Iterable


# ---------------------------------------------------------------------------
# 状态与问题码
# ---------------------------------------------------------------------------

class PromiseState(StrEnum):
    """承诺生命周期。中文值是工作台台账口径，英文名供程序判断。"""

    DRAFT = "待签发"
    ISSUED = "已签发"
    PROMISED = "已承诺"
    HANDED = "已交班"
    SUPERSEDED = "已被修订"
    CANCELLED = "已撤销"


# 允许“已签发/已承诺”视为同一已签发状态。
ISSUED_STATES = {"已签发", "已承诺", "ISSUED", "PROMISED", "ISSUED_PROMISE"}
HANDED_STATES = {"已交班", "HANDED", "HANDED_OVER", "CLOSED", "DONE"}
LOCKED_STATES = HANDED_STATES | {"已锁定", "LOCKED", "FROZEN"}


class Disposition(StrEnum):
    PROMISED = "承诺放行"
    DIRECT = "可直接交班"
    MANUAL = "转人工"
    WAITING = "等候下一批"


class CheckCode(StrEnum):
    PROMISE_LEDGER_DIFF = "PROMISE_LEDGER_DIFF"          # 承诺电量与枪账不符
    ORPHAN_GUN_ENTRY = "ORPHAN_GUN_ENTRY"                # 枪账没有对应承诺
    MISSING_GUN_ENTRY = "MISSING_GUN_ENTRY"              # 承诺缺少枪账
    PREP_TIME_SHORT = "PREP_TIME_SHORT"                 # 整备时间不足
    PROMISE_AFTER_DEPARTURE = "PROMISE_AFTER_DEPARTURE"
    GUN_BAY_COLLISION = "GUN_BAY_COLLISION"              # 同枪位同时格重复
    COACH_DOUBLE_GUN = "COACH_DOUBLE_GUN"               # 同车同分钟双枪
    FEEDER_OVERLOAD = "FEEDER_OVERLOAD"                 # 馈线超限流
    NONPOSITIVE_LEDGER = "NONPOSITIVE_LEDGER"
    UNKNOWN_DUTY = "UNKNOWN_DUTY"


class PromiseError(ValueError):
    """承诺台账基础异常，同时是 ValueError，便于 ``pytest.raises(ValueError)``。"""


class HandedPromiseError(PromiseError, PermissionError):
    """已交班承诺被改写。"""


class VersionSwitchError(PromiseError, RuntimeError):
    """新版本复核未通过，切换失败；活动版本仍是旧版。"""


class UnfulfillableGate(PromiseError):
    """全部窗口仍补不到放行门槛：转人工，不签发承诺。"""


# ---------------------------------------------------------------------------
# 宽松记录基类
# ---------------------------------------------------------------------------

class FlexRecord:
    """同时支持属性 / 下标 / 别名访问的记录。

    子类通过 ``ALIASES`` 把外部可能使用的字段名映射到规范字段。
    未声明的字段也会保存在 ``extra`` 中并可直接访问。
    """

    ALIASES: dict[str, str] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        object.__setattr__(self, "_frozen", False)
        self._values: dict[str, Any] = {}
        self._extra: dict[str, Any] = {}
        # 位置参数按子类 POSITIONAL 顺序落位。
        positional = getattr(type(self), "POSITIONAL", ())
        for name, value in zip(positional, args):
            self._values[name] = value
        for key, value in kwargs.items():
            canonical = self.ALIASES.get(key, key)
            if canonical in positional or canonical in self._CANONICAL:
                self._values[canonical] = value
            else:
                self._extra[key] = value
                self._values.setdefault(key, value)
        object.__setattr__(self, "_frozen", True)

    def __setattr__(self, name: str, value: Any) -> None:
        # _values / _extra 在 __init__ 期间通过普通赋值写入；构造完成后冻结。
        if name not in {"_frozen", "_values", "_extra"} and getattr(self, "_frozen", False):
            raise AttributeError(f"{type(self).__name__} 已冻结，承诺一经签发不得直接改写")
        object.__setattr__(self, name, value)

    def with_updates(self, **updates: Any) -> "FlexRecord":
        data = dict(self._values)
        data.update(updates)
        return type(self)(**data)

    # 规范字段集合由子类补充。
    _CANONICAL: tuple[str, ...] = ()

    def _resolve(self, name: str) -> str | None:
        if name in self._values:
            return name
        canonical = self.ALIASES.get(name)
        if canonical is not None and canonical in self._values:
            return canonical
        # 反向：允许用任一别名读到规范值。
        for alias, target in self.ALIASES.items():
            if alias == name and target in self._values:
                return target
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        resolved = self._resolve(name)
        if resolved is not None:
            return self._values[resolved]
        if name in self._extra:
            return self._extra[name]
        raise AttributeError(f"{type(self).__name__} 没有字段 {name!r}")

    def __getitem__(self, key: str) -> Any:
        resolved = self._resolve(key)
        if resolved is not None:
            return self._values[resolved]
        if key in self._extra:
            return self._extra[key]
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and self._resolve(key) is not None

    def to_dict(self, expand_aliases: bool = True) -> dict[str, Any]:
        data = _jsonable({**self._values, **self._extra})
        if expand_aliases and getattr(type(self), "ALIASES", None):
            for alias, canonical in self.ALIASES.items():
                if alias not in data and canonical in data:
                    data[alias] = data[canonical]
        return data

    # 便于断言。
    def __eq__(self, other: object) -> bool:
        if isinstance(other, FlexRecord):
            return self.to_dict() == other.to_dict()
        if isinstance(other, dict):
            return self.to_dict() == _jsonable(other)
        return NotImplemented

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        return f"{type(self).__name__}({self.to_dict()!r})"


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, FlexRecord):
        return value.to_dict()
    if isinstance(value, StrEnum):
        return str(value)
    return value


# ---------------------------------------------------------------------------
# 核心记录
# ---------------------------------------------------------------------------

_PROMISE_ALIASES = {
    "trip": "duty", "trip_id": "duty", "duty_id": "duty", "name": "duty", "key": "duty",
    "schedule": "duty", "id": "duty",
    "vehicle": "coach", "vehicle_id": "coach", "coach_id": "coach", "bus": "coach",
    "bus_id": "coach", "car": "coach", "plate": "coach",
    "rev": "version", "revision": "version", "version_no": "version", "v": "version",
    "state": "status", "promise_state": "status",
    "departure_minute": "departure", "depart_at": "departure", "leave_at": "departure",
    "leaves_at": "departure", "leave_minute": "departure", "due": "departure",
    "deadline": "departure",
    "prep": "prep_minutes", "buffer": "prep_minutes", "buffer_minutes": "prep_minutes",
    "turnaround": "prep_minutes", "turnaround_minutes": "prep_minutes",
    "reserve": "prep_minutes", "reserve_minutes": "prep_minutes",
    "preparation_minutes": "prep_minutes",
    "start": "charge_start", "started_at": "charge_start", "plug_at": "charge_start",
    "charging_start": "charge_start",
    "end": "charge_end", "ended_at": "charge_end", "charging_done": "charge_end",
    "last_slot": "charge_end", "last_stop": "charge_end", "charged_until": "charge_end",
    "finish": "charge_end", "finished_at": "charge_end",
    "promised_at": "promised_minute", "promise_at": "promised_minute",
    "promise_minute": "promised_minute", "release_at": "promised_minute",
    "release_minute": "promised_minute", "ready_at": "promised_minute",
    "ready_minute": "promised_minute", "committed_at": "promised_minute",
    "commit_minute": "promised_minute", "eta": "promised_minute", "at": "promised_minute",
    "minute": "promised_minute", "time": "promised_minute", "by": "promised_minute",
    "kwh": "promised_kwh", "assigned_kwh": "promised_kwh", "committed_kwh": "promised_kwh",
    "energy_kwh": "promised_kwh", "amount": "promised_kwh", "quantity": "promised_kwh",
    "added_kwh": "promised_kwh",
    "needed_kwh": "needed", "required_kwh": "needed", "gate_kwh": "needed",
    "threshold_kwh": "needed", "demand": "needed", "required": "needed",
    "can_add_kwh": "actual_kwh", "chargeable_kwh": "actual_kwh",
    "delivered_actual_kwh": "actual_kwh", "physical_kwh": "actual_kwh",
    "target_soc": "target_soc_pct", "gate_soc": "target_soc_pct",
    "end_soc_pct": "ending_soc_pct", "final_soc": "ending_soc_pct",
    "bays": "entries", "guns": "entries", "plugs": "entries", "ledger": "entries",
    "gun_entries": "entries", "cells": "entries", "allocations": "entries",
    "note": "reasons", "reason": "reasons", "notes": "reasons",
}

_PROMISE_CANONICAL = (
    "duty", "coach", "version", "status", "handed", "issued",
    "departure", "prep_minutes", "charge_start", "charge_end", "promised_minute",
    "promised_kwh", "actual_kwh", "needed", "target_soc_pct", "ending_soc_pct",
    "minutes_available", "minutes_to_gate", "limited", "entries", "reasons",
    "revision_of",
)


class ReleasePromise(FlexRecord):
    """一份不可变的释放承诺。"""

    ALIASES = _PROMISE_ALIASES
    _CANONICAL = _PROMISE_CANONICAL
    POSITIONAL = ("duty", "promised_minute", "promised_kwh", "charge_end", "departure")

    def __post_init_like__(self) -> None:  # 兼容数据类风格调用（不会自动调用）
        pass

    # -- 状态谓词 ---------------------------------------------------------
    @property
    def handed(self) -> bool:  # type: ignore[override]
        value = self._values.get("handed")
        if value is not None:
            return bool(value)
        return str(self._values.get("status", "")) in HANDED_STATES

    @property
    def issued(self) -> bool:
        value = self._values.get("issued")
        if value is not None:
            return bool(value)
        status = str(self._values.get("status", ""))
        return status in ISSUED_STATES or status in HANDED_STATES

    @property
    def locked(self) -> bool:
        return self.handed or str(self._values.get("status", "")) in LOCKED_STATES

    @property
    def release_at(self) -> Any:
        return self._values.get("promised_minute")

    @property
    def ready_at(self) -> Any:
        return self._values.get("promised_minute")

    @property
    def minute(self) -> Any:
        return self._values.get("promised_minute")

    @property
    def kwh(self) -> Any:
        return self._values.get("promised_kwh")

    @property
    def last_slot(self) -> Any:
        return self._values.get("charge_end")

    def as_evidence(self) -> dict[str, Any]:
        return self.to_dict()


# 常见别名。
Promise = ReleasePromise
ReleaseCommitment = ReleasePromise
Commitment = ReleasePromise


_ENTRY_ALIASES = {
    "gun": "bay", "gun_id": "bay", "bay_id": "bay", "plug": "bay", "plug_id": "bay",
    "charger": "bay", "charger_id": "bay", "spot": "bay",
    "feed": "circuit", "feeder": "circuit", "circuit_id": "circuit",
    "start_minute": "start", "from": "start", "begin": "start", "started_at": "start",
    "stop": "end", "end_minute": "end", "to": "end", "finish": "end", "ended_at": "end",
    "quantity": "kwh", "energy": "kwh", "stored_kwh": "kwh", "amount": "kwh",
    "kw": "input_kw", "power_kw": "input_kw", "available_kw": "input_kw",
    "outlet_kw": "draw_kw", "effective_kw": "draw_kw", "rated_kw": "nameplate_kw",
    "promise_version": "version",
}

_ENTRY_CANONICAL = (
    "duty", "coach", "bay", "circuit", "start", "end", "minutes", "kwh",
    "input_kw", "draw_kw", "nameplate_kw", "version",
)


class GunEntry(FlexRecord):
    """枪账中的一条充放电记录（按车 / 枪位 / 时格）。"""

    ALIASES = _ENTRY_ALIASES
    _CANONICAL = _ENTRY_CANONICAL
    POSITIONAL = ("duty", "bay", "start", "end", "kwh")

    @property
    def minutes(self) -> Any:
        if "minutes" in self._values and self._values["minutes"] is not None:
            return self._values["minutes"]
        start, end = self._values.get("start"), self._values.get("end")
        if start is not None and end is not None:
            return end - start
        return None

    @property
    def stop(self) -> Any:
        return self._values.get("end")

    @property
    def raw_grid_kw(self) -> Decimal:
        """与既有 Allocation.raw_grid_kw 同口径：电量 * 60 / 分钟。"""
        kwh = self._values.get("kwh")
        minutes = self.minutes
        if kwh is None or not minutes:
            return Decimal(0)
        return Decimal(str(kwh)) * Decimal(60) / Decimal(minutes)

    @property
    def kwh(self) -> Any:
        return self._values.get("kwh")


LedgerEntry = GunEntry
GunAccountEntry = GunEntry
AllocationEntry = GunEntry


class Issue(FlexRecord):
    ALIASES = {"code": "name", "identity": "key", "detail": "message", "evidence": "message"}
    _CANONICAL = ("name", "key", "message", "duty", "expected", "actual")
    POSITIONAL = ("name", "key", "message")

    @property
    def code(self) -> Any:
        return self._values.get("name")

    @property
    def duty(self) -> Any:
        return self._values.get("duty")


class Reconciliation(FlexRecord):
    """三方复核结论。``ok/balanced/ready/valid`` 任一命名都可访问。"""

    _CANONICAL = (
        "ok", "balanced", "ready", "valid", "issues", "checks",
        "promised_kwh", "ledger_kwh", "difference_kwh", "promise_count",
        "entry_count", "fingerprint", "version",
    )

    @property
    def ok(self) -> bool:
        return not self._values.get("issues")

    @property
    def balanced(self) -> bool:
        return self.ok

    @property
    def ready(self) -> bool:
        return self.ok

    @property
    def valid(self) -> bool:
        return self.ok

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(str(issue.get("name")) for issue in self._values.get("issues", ()))

    @property
    def issue_codes(self) -> tuple[str, ...]:
        return self.codes

    def __bool__(self) -> bool:
        return self.ok


BoardCheck = Reconciliation
CrossCheck = Reconciliation
ReconciliationReport = Reconciliation


# ---------------------------------------------------------------------------
# 按键（车次）与下标都可访问的行集合
# ---------------------------------------------------------------------------

class KeyedRows(tuple):
    """既像 tuple 一样按下标 / 迭代，又可用车次字符串取行。"""

    def __new__(cls, rows: Iterable[Any] = (), key: str = "duty"):
        items = tuple(rows)
        obj = super().__new__(cls, items)
        return obj

    def __init__(self, rows: Iterable[Any] = (), key: str = "duty") -> None:
        self._key_field = key
        self._map: dict[str, Any] = {}
        for row in self:
            value = _row_key(row, key)
            if value is not None:
                self._map.setdefault(str(value), row)

    def __getitem__(self, item: Any):
        if isinstance(item, str):
            if item in self._map:
                return self._map[item]
            raise KeyError(item)
        return tuple.__getitem__(self, item)

    def get(self, item: str, default: Any = None) -> Any:
        return self._map.get(item, default)

    def duties(self) -> tuple[str, ...]:
        return tuple(self._map)

    def as_list(self) -> list[dict[str, Any]]:
        return [row.to_dict() if isinstance(row, FlexRecord) else _jsonable(row) for row in self]


def _row_key(row: Any, key: str) -> Any:
    if isinstance(row, FlexRecord):
        return row.get(key)
    if isinstance(row, dict):
        return row.get(key) or row.get("duty") or row.get("id")
    return getattr(row, key, None) or getattr(row, "duty", None)


# ---------------------------------------------------------------------------
# 版本快照
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class BoardVersion:
    number: int
    promises: KeyedRows = field(default_factory=KeyedRows)
    entries: KeyedRows = field(default_factory=KeyedRows)
    manual: KeyedRows = field(default_factory=KeyedRows)
    waiting: KeyedRows = field(default_factory=KeyedRows)
    check: Reconciliation | None = None
    created_from: str | None = None
    note: str | None = None

    # -- 常见别名 ---------------------------------------------------------
    @property
    def version(self) -> int:
        return self.number

    @property
    def id(self) -> int:
        return self.number

    @property
    def ledger(self) -> KeyedRows:
        return self.entries

    @property
    def gun_account(self) -> KeyedRows:
        return self.entries

    @property
    def guns(self) -> KeyedRows:
        return self.entries

    @property
    def cells(self) -> KeyedRows:
        return self.entries

    @property
    def records(self) -> KeyedRows:
        # 承诺 + 人工 + 等候的全量行，供工作台渲染。
        return KeyedRows(tuple(self.promises) + tuple(self.manual) + tuple(self.waiting))

    # -- 兼容不同命名的容器访问 ------------------------------------------
    _KEY_ALIASES = {
        "release_promises": "promises", "promise_list": "promises", "all_promises": "promises",
        "gun_ledger": "entries", "ledger_entries": "entries", "gun_account": "entries",
        "allocations": "entries", "cells": "entries", "guns": "entries",
        "manual_reviews": "manual", "manual_cases": "manual", "held": "manual",
        "waiting_buses": "waiting", "queue": "waiting",
        "reconciliation": "check", "cross_check": "check", "audit": "check", "review": "check",
        "number": "number", "version_number": "number", "v": "number",
    }

    _ITEM_FIELDS = {
        "number", "version", "id", "promises", "entries", "manual", "waiting", "check",
        "note", "created_from", "ok", "balanced", "ledger", "gun_account", "guns",
        "cells", "records", "reconciliation", "cross_check", "audit", "review",
        "current_version",
    }

    def __getitem__(self, key: str) -> Any:
        if key in self._KEY_ALIASES:
            return getattr(self, self._KEY_ALIASES[key])
        if key in self._ITEM_FIELDS:
            return getattr(self, key)
        # 未知字符串：按车次在承诺 / 人工 / 等候中查找。
        if isinstance(key, str):
            for group in (self.promises, self.manual, self.waiting):
                row = group.get(key) if hasattr(group, "get") else None
                if row is not None:
                    return row
        raise KeyError(key)

    def keys(self):
        return ("version", "ok", "promises", "ledger", "manual", "waiting", "check")

    def values(self):
        return tuple(self[key] for key in self.keys())

    def items(self):
        return tuple((key, self[key]) for key in self.keys())

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and (key in self._KEY_ALIASES or hasattr(self, key))

    @property
    def ok(self) -> bool:
        return self.check is not None and self.check.ok

    @property
    def balanced(self) -> bool:
        return self.ok

    def promise(self, duty: str) -> ReleasePromise | None:
        return self.promises.get(duty)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.number,
            "ok": self.ok,
            "note": self.note,
            "created_from": self.created_from,
            "promises": [p.to_dict() for p in self.promises],
            "ledger": [e.to_dict() for e in self.entries],
            "manual": [m.to_dict() if isinstance(m, FlexRecord) else m for m in self.manual],
            "waiting": [w.to_dict() if isinstance(w, FlexRecord) else w for w in self.waiting],
            "check": self.check.to_dict() if self.check else None,
        }


def ensure_finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} 不能是布尔值")
    number = float(value)
    if not isfinite(number):
        raise ValueError(f"{name} 必须是有限数值")
    return number


def __getattr__(name: str):
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
