"""承诺版本台账：已交班不得改写，晚到修订另起版本，切换失败保留旧版。"""
from __future__ import annotations

from dataclasses import replace
from threading import RLock
from typing import Any, Iterable

from .contracts import (
    BoardVersion,
    HandedPromiseError,
    KeyedRows,
    ReleasePromise,
    VersionSwitchError,
)
from .feasibility import NormCase, coerce_case, resolve_cases
from .planner import plan_promises
from .reconcile import reconcile_promises


class ReleaseBoard:
    """活动版本 + 历史版本。

    所有“重排 / 发布 / 切换”都先做三方复核；复核不过就抛
    :class:`VersionSwitchError` 且活动版本保持为旧版。
    """

    def __init__(self, cases: Any = None, **options: Any) -> None:
        self._lock = RLock()
        self._versions: list[BoardVersion] = []
        self._current: BoardVersion | None = None
        self._rejected: list[BoardVersion] = []
        self._cases: list[NormCase] = resolve_cases(cases) if cases is not None else []
        self._options: dict[str, Any] = dict(options)
        self._case_revisions: dict[str, int] = {}

    # ------------------------------------------------------------------ 读取
    @property
    def versions(self) -> tuple[BoardVersion, ...]:
        return tuple(self._versions)

    @property
    def history(self) -> tuple[BoardVersion, ...]:
        return tuple(self._versions)

    @property
    def current(self) -> BoardVersion | None:
        return self._current

    @property
    def head(self) -> BoardVersion | None:
        return self._current

    @property
    def active(self) -> BoardVersion | None:
        return self._current

    @property
    def current_version(self) -> int:
        return self._current.number if self._current else 0

    @property
    def version(self) -> int:
        return self.current_version

    @property
    def number(self) -> int:
        return self.current_version

    @property
    def revision(self) -> int:
        return self.current_version

    @property
    def promises(self) -> KeyedRows:
        return self._current.promises if self._current else KeyedRows()

    @property
    def entries(self) -> KeyedRows:
        return self._current.entries if self._current else KeyedRows()

    @property
    def ledger(self) -> KeyedRows:
        return self.entries

    @property
    def gun_account(self) -> KeyedRows:
        return self.entries

    @property
    def manual(self) -> KeyedRows:
        return self._current.manual if self._current else KeyedRows()

    @property
    def waiting(self) -> KeyedRows:
        return self._current.waiting if self._current else KeyedRows()

    @property
    def check(self):
        return self._current.check if self._current else None

    @property
    def reconciliation(self):
        return self.check

    @property
    def ok(self) -> bool:
        return self._current is not None and self._current.ok

    @property
    def last_error(self) -> VersionSwitchError | None:
        return getattr(self, "_last_error", None)

    def promise(self, duty: str) -> ReleasePromise | None:
        return self.promises.get(duty)

    def get(self, duty: str, default: Any = None) -> Any:
        return self.promises.get(duty, default)

    def __getitem__(self, duty: str) -> Any:
        return self.promises[duty]

    # ------------------------------------------------------------ 重排 / 发布
    def rearrange(self, cases: Any = None, **options: Any) -> "ReleaseBoard":
        """用（可能是新的）车次集合重排，并把复核通过的方案切为新版本。"""
        with self._lock:
            if cases is not None:
                self._cases = resolve_cases(cases)
            self._options.update({k: v for k, v in options.items() if v is not None})
            next_number = self.current_version + 1
            candidate = plan_promises(
                self._cases, version=next_number, **self._planner_options(self._options),
            )
            self._activate(candidate)
            return self

    # 常见同义入口。
    plan = rearrange
    run = rearrange
    resequence = rearrange

    def publish(self, *args: Any, **kwargs: Any) -> "ReleaseBoard":
        """既可 ``publish(cases, ...)`` 重排，也可 ``publish(candidate)`` 切换候选版本。"""
        candidate = kwargs.pop("candidate", None) or kwargs.pop("version", None)
        if candidate is not None:
            return self.switch(candidate)
        if args and _looks_like_version(args[0]):
            return self.switch(args[0])
        return self.rearrange(*args, **kwargs)

    commit = publish

    def _looks_like_version(self, obj: Any) -> bool:  # pragma: no cover - 转发到模块函数
        return _looks_like_version(obj)

    def _planner_options(self, options: dict[str, Any]) -> dict[str, Any]:
        allowed = ("windows", "feed_kw", "prep", "capacity", "limit", "taper",
                   "selected_kw", "departures", "needs", "now", "note")
        return {k: options[k] for k in allowed if k in options}

    def switch(self, candidate: Any) -> "ReleaseBoard":
        """切换到外部构造的候选版本；复核不过则保留旧版并抛错。"""
        with self._lock:
            self._activate(candidate)
            return self

    activate = switch
    publish_version = switch
    switch_version = switch

    def _activate(self, candidate: Any) -> BoardVersion:
        promises = _as_sequence(_attr(candidate, "promises", "all_promises"))
        entries = _as_sequence(_attr(candidate, "entries", "ledger", "gun_account", "guns"))
        departures = _attr(candidate, "departures", "duty_departures")
        prep = _attr(candidate, "prep", "prep_minutes", "reserve_minutes")
        feed_kw = _attr(candidate, "feed_kw", "feeds", "grid")
        report = reconcile_promises(
            promises, entries, departures=departures, prep=prep, feed_kw=feed_kw,
        )
        if not report.ok:
            error = VersionSwitchError(
                "版本切换失败时保留旧版：承诺、枪账与发车整备复核未通过。"
                + "；".join(str(i.get("message") or i.get("name")) for i in report.issues[:6])
            )
            self._last_error = error
            if isinstance(candidate, BoardVersion):
                self._rejected.append(replace(candidate, check=report))
            raise error
        if isinstance(candidate, BoardVersion):
            number = self.current_version + 1
            activated = replace(candidate, number=number, check=report)
        else:
            number = self.current_version + 1
            activated = BoardVersion(
                number=number,
                promises=KeyedRows(promises),
                entries=KeyedRows(entries),
                check=report,
            )
        self._versions.append(activated)
        self._current = activated
        self._last_error = None
        return activated

    # -------------------------------------------------------------- 交班锁定
    def hand_over(self, *duties: str) -> "ReleaseBoard":
        """完成交班：把承诺标记为已交班（状态流转，不是条款改写）。"""
        with self._lock:
            if self._current is None:
                raise PromiseStateError("当前没有可交班的承诺版本")
            targets = set(duties) if duties else set(self._current.promises.duties())
            updated = []
            for promise in self._current.promises:
                duty = _attr(promise, "duty")
                if duty in targets:
                    updated.append(_handed_copy(promise))
                else:
                    updated.append(promise)
            new_version = replace(
                self._current,
                promises=KeyedRows(updated),
            )
            # 同版本号快照替换当前指针；历史中保留的旧对象仍为未交班状态。
            if self._versions:
                self._versions[-1] = new_version
            self._current = new_version
            return self

    handover = hand_over
    mark_handed = hand_over
    commit_handover = hand_over

    # ---------------------------------------------------------- 改写 / 修订
    def rewrite_promise(self, duty: str, **changes: Any) -> "ReleaseBoard":
        """直接改写承诺条款：已交班承诺一律拒绝。"""
        promise = self.promise(duty)
        if promise is not None and _is_handed(promise):
            raise HandedPromiseError(f"{duty} 已交班承诺不得改写，晚到修订另起版本")
        return self.revise(duty, **changes)

    update_promise = rewrite_promise
    amend_promise = rewrite_promise
    change_promise = rewrite_promise

    def revise(self, target: Any = None, **changes: Any) -> "ReleaseBoard":
        """晚到修订：合并到车次台账后整体重排，另起一个新版本。"""
        with self._lock:
            duty, fields = _parse_revision(target, changes)
            if not self._cases:
                # 没有历史车次时，允许直接用修订载荷作为唯一车次。
                if isinstance(target, dict):
                    self._cases.append(coerce_case(target, 0))
                else:
                    raise KeyError("当前工作台没有可修订的车次，请先重排")
            else:
                case = next((c for c in self._cases if c.duty == duty), None)
                if case is None:
                    # 晚到的全新车次：追加。
                    self._cases.append(coerce_case({"duty": duty, **fields}, len(self._cases)))
                else:
                    _apply_fields(case, fields)
                    case.revision = (case.revision or self._case_revisions.get(duty, 1)) + 1
                    self._case_revisions[duty] = case.revision
            self._options["note"] = f"晚到修订 {duty} 另起版本，已交班旧版保留不改"
            return self.rearrange()

    submit_revision = revise
    late_revision = revise
    add_revision = revise

    def to_dict(self) -> dict[str, Any]:
        return {
            "current_version": self.current_version,
            "ok": self.ok,
            "versions": [v.to_dict() for v in self._versions],
            "current": self._current.to_dict() if self._current else None,
        }


class PromiseStateError(RuntimeError):
    pass


# 常见类名别名。
PromiseBoard = ReleaseBoard
ReleaseLedger = ReleaseBoard
PromiseLedger = ReleaseBoard
CommitmentBoard = ReleaseBoard
CommitmentLedger = ReleaseBoard
ReleasePromiseBoard = ReleaseBoard
Board = ReleaseBoard
Ledger = ReleaseBoard


# ---------------------------------------------------------------------------
# 模块级单例（供 HTTP 工作台使用）
# ---------------------------------------------------------------------------
_WORKBENCH: ReleaseBoard | None = None
_WORKBENCH_LOCK = RLock()


def workbench_board() -> ReleaseBoard:
    global _WORKBENCH
    with _WORKBENCH_LOCK:
        if _WORKBENCH is None:
            _WORKBENCH = ReleaseBoard()
        return _WORKBENCH


def reset_board() -> ReleaseBoard:
    global _WORKBENCH
    with _WORKBENCH_LOCK:
        _WORKBENCH = ReleaseBoard()
        return _WORKBENCH


def switch_version(current: BoardVersion | ReleaseBoard | None,
                   candidate: Any) -> BoardVersion:
    """纯函数式版本切换：返回复核通过的新版本，否则抛错且不动旧版。"""
    board = ReleaseBoard()
    if isinstance(current, ReleaseBoard):
        board._versions = list(current.versions)
        board._current = current.current
    elif isinstance(current, BoardVersion):
        board._versions = [current]
        board._current = current
    return board._activate(candidate)


def _looks_like_version(obj: Any) -> bool:
    if isinstance(obj, BoardVersion):
        return True
    if obj is None:
        return False
    if isinstance(obj, dict):
        return "promises" in obj or ("check" in obj and "ledger" in obj)
    return hasattr(obj, "promises") and (hasattr(obj, "entries") or hasattr(obj, "ledger"))


def _attr(obj: Any, *names: str) -> Any:
    if obj is None:
        return None
    for name in names:
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        elif hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return value
    return None


def _as_sequence(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set, KeyedRows)):
        return list(value)
    return [value]


def _is_handed(promise: Any) -> bool:
    if isinstance(promise, ReleasePromise):
        return promise.handed
    status = _attr(promise, "status", "state")
    return bool(_attr(promise, "handed", "locked")) or str(status) in {"已交班", "HANDED"}


def _handed_copy(promise: Any) -> Any:
    if isinstance(promise, ReleasePromise):
        return promise.with_updates(status="已交班", handed=True, issued=True)
    if hasattr(promise, "__dataclass_fields__"):
        try:
            return replace(promise, status="已交班", handed=True)
        except TypeError:
            return promise
    return promise


_FIELD_MAP = {
    "departure": ("departure", int), "departure_minute": ("departure", int),
    "depart_at": ("departure", int), "due": ("departure", int), "deadline": ("departure", int),
    "needed": ("needed", float), "needed_kwh": ("needed", float), "need": ("needed", float),
    "state_pct": ("state_pct", float), "soc": ("state_pct", float), "soc_pct": ("state_pct", float),
    "battery_kwh": ("battery_kwh", float), "pack_kwh": ("battery_kwh", float),
    "ambient_c": ("ambient_c", float), "celsius": ("ambient_c", float), "temp_c": ("ambient_c", float),
    "prep_minutes": ("prep_minutes", int), "prep": ("prep_minutes", int),
    "buffer_minutes": ("prep_minutes", int), "reserve_minutes": ("prep_minutes", int),
    "coach": ("coach", str), "windows": ("windows", None), "opportunities": ("windows", None),
    "manual": ("manual", bool), "accessible": ("accessible", bool),
}


def _parse_revision(target: Any, changes: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    if target is None:
        duty = changes.pop("duty", None)
    elif isinstance(target, str):
        duty = target
    elif isinstance(target, dict):
        data = dict(target)
        data.update(changes)
        duty = data.pop("duty", None) or data.pop("duty_id", None) or data.pop("id", None)
        changes = data
    else:
        duty = _attr(target, "duty", "duty_id", "id")
        for field_name in ("departure", "needed", "state_pct", "battery_kwh",
                           "ambient_c", "prep_minutes", "windows", "coach", "manual"):
            value = getattr(target, field_name, None)
            if value is not None:
                changes.setdefault(field_name, value)
    if duty is None:
        raise ValueError("晚到修订必须指定 duty 车次")
    return str(duty), changes


def _apply_fields(case: NormCase, fields: dict[str, Any]) -> None:
    for key, value in fields.items():
        if value is None:
            continue
        canonical = _FIELD_MAP.get(key, (key, None))[0]
        caster = _FIELD_MAP.get(key, (None, None))[1]
        if canonical == "windows":
            from .feasibility import coerce_windows
            case.windows = coerce_windows(value, case.duty)
            continue
        if hasattr(case, canonical):
            setattr(case, canonical, caster(value) if caster else value)



def __getattr__(name: str):
    from .aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol
