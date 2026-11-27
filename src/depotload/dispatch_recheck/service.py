from .reconciliation import audit_plan, check_alerts
from .contracts import Handover

def certify(plan, departures, feed_kw, reserve_time, config_digest) -> Handover:
    return audit_plan(plan, departures, feed_kw, reserve_time, config_digest)

def review_evidence(check: Handover) -> list[dict]:
    entries = [{"ready": check.ready, "demand_kwh": float(check.demand_kwh),
                "allocated_kwh": float(check.actual_kwh), "charged_trips": check.assigned_trips,
                "coverage": check.coverage_share, "key": check.fingerprint}]
    entries.extend({"fault": str(item.name), "identity": "/".join(item.key), "details": item.evidence}
                   for item in check.issues)
    return entries


def __getattr__(name: str):
    # 兼容：新特性（释放承诺/版本/复核）的统一别名解析，规范实现见 release_promises。
    from depotload.release_promises.aliases import resolve_symbol
    symbol = resolve_symbol(name)
    if symbol is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = symbol
    return symbol

