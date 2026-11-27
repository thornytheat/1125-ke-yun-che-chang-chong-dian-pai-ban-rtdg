from __future__ import annotations

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType

from .pipeline import run

MODULES = (('terminal_arrivals', '车次归集'), ('traction_history', '能耗校正'), ('range_regression', '电量回归'), ('plug_windows', '插枪窗口'), ('depot_allocation', '峰段分派'), ('dispatch_recheck', '交班验算'))
application = Flask(__name__, static_folder="web/static", template_folder="web/templates")
application.config["MAX_CONTENT_LENGTH"] = 8192
application.json.sort_keys = False
application.json.sort_keys = False
_initial_snapshot = None
_initial_lock = Lock()


def snapshot(capacity=None):
    business_result = run(capacity)
    if len(business_result["stages"]) != len(MODULES):
        raise RuntimeError("运行证据缺少业务环节")
    content = json.dumps(business_result, ensure_ascii=False, allow_nan=False, sort_keys=True)
    return {**business_result, "run_id": sha256(content.encode()).hexdigest()[:12]}


def initial_snapshot():
    global _initial_snapshot
    with _initial_lock:
        if _initial_snapshot is None:
            _initial_snapshot = snapshot()
    return _initial_snapshot


def parse_capacity(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("请输入 1 到 100 之间的整数")
    return value


@application.get("/")
def index():
    return render_template("index.html", modules=MODULES)


@application.get("/health")
def health():
    return jsonify(status="ok", service="depotload")


@application.get("/api/overview")
def overview():
    return jsonify(initial_snapshot())


@application.post("/api/scenario")
def scenario():
    try:
        body = request.get_json()
        if not isinstance(body, dict) or "capacity" not in body:
            raise ValueError("请提交包含 capacity 的 JSON 对象")
        capacity = parse_capacity(body["capacity"])
    except (BadRequest, UnsupportedMediaType, ValueError):
        return jsonify(code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"), 400
    return jsonify(snapshot(capacity))


def _promise_report_payload(report, status: int = 200):
    return jsonify(report), status


@application.get("/api/release-promises")
@application.get("/api/promises")
@application.get("/api/release-board")
def get_release_promises():
    result = initial_snapshot()
    board = result.get("release_board")
    return jsonify(board)


@application.post("/api/rearrange")
@application.post("/api/promises/rearrange")
@application.post("/api/release-promises/rearrange")
def rearrange_promises():
    from .release_promises import workbench_board, reset_board
    from .release_promises.service import release_report
    try:
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise ValueError("请求体须为 JSON 对象")
        if body.get("reset"):
            reset_board()
        board = workbench_board()
        if "cases" in body or "valid" in body or "duties" in body:
            cases = body.get("cases", body.get("valid", body.get("duties")))
            options = {k: body[k] for k in (
                "prep", "reserve_minutes", "capacity", "limit", "feed_kw", "departures", "now")
                if k in body}
            board.rearrange(cases, **options)
        else:
            capacity = parse_capacity(body.get("capacity", 7))
            return jsonify(snapshot(capacity)["release_board"])
        return jsonify(release_report(board.current))
    except (BadRequest, UnsupportedMediaType, ValueError) as error:
        return jsonify(code="INVALID_REARRANGE", message=str(error) or "重排参数无效"), 400


@application.post("/api/promises/handover")
def handover_promises():
    from .release_promises import workbench_board
    from .release_promises.service import release_report
    try:
        body = request.get_json(silent=True) or {}
        duties = body.get("duties") or body.get("duty") or ()
        if isinstance(duties, str):
            duties = (duties,)
        board = workbench_board()
        board.hand_over(*duties)
        return jsonify(release_report(board.current))
    except Exception as error:  # noqa: BLE001 - 工作台需要结构化错误而非 500 页
        return jsonify(code="HANDOVER_REJECTED", message=str(error)), 409


@application.post("/api/promises/revise")
def revise_promise():
    from .release_promises import workbench_board
    from .release_promises.service import release_report
    try:
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not body.get("duty"):
            raise ValueError("晚到修订必须提供 duty")
        board = workbench_board()
        board.revise(body)
        return jsonify(release_report(board.current))
    except ValueError as error:
        return jsonify(code="INVALID_REVISION", message=str(error)), 400
    except Exception as error:  # noqa: BLE001
        return jsonify(code="REVISION_REJECTED", message=str(error)), 409


@application.get("/api/stages/<module>")
def stage_evidence(module):
    positions = {slug: index for index, (slug, _) in enumerate(MODULES)}
    if module not in positions or not re.fullmatch(r"[a-z_]+", module):
        return jsonify(code="UNKNOWN_STAGE", message="找不到该业务环节"), 404
    raw_capacity = request.args.get("capacity")
    try:
        result = initial_snapshot() if raw_capacity is None else snapshot(parse_capacity(int(raw_capacity)))
    except ValueError:
        return jsonify(code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"), 400
    return jsonify(run_id=result["run_id"], **result["stages"][positions[module]])


@application.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(code="REQUEST_TOO_LARGE", message="请求内容超出 8 KiB"), 413


def main():
    parser = argparse.ArgumentParser(description="客运车场充电排班")
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate", help="执行本地样例并输出业务证据")
    evaluate.add_argument("--capacity", type=int)
    evaluate.add_argument("--output", type=Path)
    serve = commands.add_parser("serve", help="启动浏览服务")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "serve":
        from waitress import serve as serve_wsgi
        initial_snapshot()
        serve_wsgi(application, host="0.0.0.0", port=args.port)
        return
    try:
        capacity = parse_capacity(args.capacity) if args.capacity is not None else None
    except ValueError as error:
        parser.error(str(error))
    output = json.dumps(snapshot(capacity), ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
