"""钻孔终孔与钻探日志末轮审阅的交接逻辑。

一次交接只绑定一个钻孔的最后一个钻进回次：

* 终孔确认时按本孔（不是本项目）的末轮班报签发「终孔完成回执」；
* 末轮班报「审阅通过」时签发「审阅回执」，与终孔回执引用同一班报；
* 两张回执的编号、所引班报和回次都是确定的，重复请求（断线重试、并发重试）
  返回同一结果，不会新增或重复签阅班报；
* 早于末轮的已审阅班报、已封孔钻孔都不参与本轮交接，保持原状态。

交接状态直接挂在钻孔档案和钻探记录上，不另建独立表：回查记录本身就能看到
回执和交接编号，数据仓库重置时交接状态也随之回到初始值。所有入口在同一把
模块锁内串行完成，保证并发终孔与审阅看到同一份末轮记录。
"""
from __future__ import annotations

import copy
import re
import threading
from datetime import datetime
from typing import Any

from app.services.base import ActionOutcome
from app.store import store

BOREHOLE_MODULE = "borehole_record"
LOG_MODULE = "drilling_log"

FINALIZED = "已终孔"
SEALED = "已封孔"
REVIEWED = "已审阅"

_LOCK = threading.RLock()
# 幂等键跨记录生效：同一个键被复用到另一笔交接请求时直接拒绝。
_REQUEST_KEYS: dict[str, str] = {}

_ROUND_PATTERN = re.compile(r"第\s*(\d+)\s*回次")
_NUMBER_PATTERN = re.compile(r"(\d+)")

# 回执/交接字段名 -> 统一的内部键名，兼容调用方带来的不同写法。
_FIELD_ALIASES: tuple[tuple[str, str], ...] = (
    ("班报id", "log_id"), ("log_id", "log_id"),
    ("drilling_log_id", "log_id"), ("last_log_id", "log_id"),
    ("final_log_id", "log_id"),
    ("最后回次", "round"), ("回次", "round"),
    ("round", "round"), ("last_round", "round"), ("final_round", "round"),
    ("钻孔编号", "borehole"), ("borehole", "borehole"),
    ("borehole_number", "borehole"),
    ("交接编号", "handover_id"), ("handover_id", "handover_id"),
    ("回执编号", "receipt_id"), ("receipt_id", "receipt_id"),
    ("终孔回执编号", "receipt_id"), ("final_receipt_id", "receipt_id"),
    ("handover_no", "handover_id"), ("receipt_no", "receipt_id"),
)

_HANDOVER_KEYS = (
    "交接", "交接编号", "handover_id", "交接完成", "completed",
    "终孔回执", "终孔完成回执", "final_receipt", "receipt",
    "最后回次", "last_round", "last_log_id", "交接请求键",
)
_LOG_HANDOVER_KEYS = (
    "审阅回执", "review_receipt", "receipt", "交接编号", "handover_id",
    "交接请求键",
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def round_number(label: Any) -> int:
    """从「第N回次」中取出回次序号；取不到时退回第一个数字。"""
    text = str(label or "")
    match = _ROUND_PATTERN.search(text) or _NUMBER_PATTERN.search(text)
    return int(match.group(1)) if match else 0


def _log_sort_key(row: dict[str, Any]) -> tuple[int, int]:
    return round_number(row.get("钻进回次")), int(row.get("id", 0) or 0)


def last_log_for_borehole(borehole_number: str) -> dict[str, Any] | None:
    """只在本孔班报里找最后回次，绝不跨孔。"""
    logs = [
        row for row in store.rows(LOG_MODULE)
        if str(row.get("钻孔编号", "")) == str(borehole_number)
    ]
    return max(logs, key=_log_sort_key) if logs else None


def _borehole_row(borehole_id: int) -> dict[str, Any] | None:
    return store.find(BOREHOLE_MODULE, borehole_id)


def _borehole_of_log(log: dict[str, Any]) -> dict[str, Any] | None:
    number = str(log.get("钻孔编号", ""))
    for row in store.rows(BOREHOLE_MODULE):
        if str(row.get("钻孔编号", "")) == number:
            return row
    return None


def _handover_id(borehole: dict[str, Any], log: dict[str, Any]) -> str:
    return f"HJ-{int(borehole.get('id', 0))}-{int(log.get('id', 0))}"


def _final_receipt_id(borehole: dict[str, Any], log: dict[str, Any]) -> str:
    return f"ZKH-{int(borehole.get('id', 0))}-{int(log.get('id', 0))}"


def _review_receipt_id(log: dict[str, Any]) -> str:
    return f"SYH-{int(log.get('id', 0))}"


def _new_final_receipt(
    borehole: dict[str, Any], log: dict[str, Any], handover_id: str,
) -> dict[str, Any]:
    receipt_id = _final_receipt_id(borehole, log)
    issued = _now()
    return {
        "回执编号": receipt_id,
        "receipt_id": receipt_id,
        "类型": "终孔完成回执",
        "type": "borehole_finalized",
        "钻孔编号": borehole.get("钻孔编号", ""),
        "borehole": borehole.get("钻孔编号", ""),
        "钻孔记录id": int(borehole.get("id", 0)),
        "borehole_id": int(borehole.get("id", 0)),
        "所属项目": borehole.get("所属项目", ""),
        "project": borehole.get("所属项目", ""),
        "最后回次": log.get("钻进回次", ""),
        "round": log.get("钻进回次", ""),
        "最后回次序号": round_number(log.get("钻进回次")),
        "班报id": int(log.get("id", 0)),
        "log_id": int(log.get("id", 0)),
        "交接编号": handover_id,
        "handover_id": handover_id,
        "交接状态": "待审阅",
        "status": "待审阅",
        "交接完成": False,
        "completed": False,
        "审阅回执编号": None,
        "review_receipt_id": None,
        "签发时间": issued,
        "issued_at": issued,
    }


def _new_review_receipt(
    log: dict[str, Any],
    handover_id: str,
    borehole: dict[str, Any] | None = None,
) -> dict[str, Any]:
    receipt_id = _review_receipt_id(log)
    issued = _now()
    return {
        "回执编号": receipt_id,
        "receipt_id": receipt_id,
        "类型": "末轮审阅回执",
        "type": "log_reviewed",
        "钻孔编号": log.get("钻孔编号", ""),
        "borehole": log.get("钻孔编号", ""),
        "钻孔记录id": int((borehole or {}).get("id", 0)),
        "borehole_id": int((borehole or {}).get("id", 0)),
        "所属项目": (borehole or {}).get("所属项目", ""),
        "project": (borehole or {}).get("所属项目", ""),
        "班报id": int(log.get("id", 0)),
        "log_id": int(log.get("id", 0)),
        "回次": log.get("钻进回次", ""),
        "最后回次": log.get("钻进回次", ""),
        "round": log.get("钻进回次", ""),
        "交接编号": handover_id,
        "handover_id": handover_id,
        "审阅状态": REVIEWED,
        "status": REVIEWED,
        "交接状态": "待终孔",
        "交接完成": False,
        "completed": False,
        "签发时间": issued,
        "issued_at": issued,
    }


def _new_handover(
    borehole: dict[str, Any], log: dict[str, Any],
) -> dict[str, Any]:
    handover_id = _handover_id(borehole, log)
    created = _now()
    return {
        "交接编号": handover_id,
        "handover_id": handover_id,
        "钻孔编号": borehole.get("钻孔编号", ""),
        "borehole": borehole.get("钻孔编号", ""),
        "钻孔记录id": int(borehole.get("id", 0)),
        "borehole_id": int(borehole.get("id", 0)),
        "所属项目": borehole.get("所属项目", ""),
        "project": borehole.get("所属项目", ""),
        "最后回次": log.get("钻进回次", ""),
        "round": log.get("钻进回次", ""),
        "最后回次序号": round_number(log.get("钻进回次")),
        "班报id": int(log.get("id", 0)),
        "log_id": int(log.get("id", 0)),
        "终孔完成": False,
        "审阅完成": False,
        "交接状态": "待终孔",
        "status": "待终孔",
        "完成": False,
        "completed": False,
        "终孔回执": None,
        "审阅回执": None,
        "final_receipt": None,
        "review_receipt": None,
        "创建时间": created,
        "created_at": created,
        "完成时间": None,
        "completed_at": None,
    }


def _all_handovers() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for row in store.rows(BOREHOLE_MODULE):
        handover = row.get("交接")
        if isinstance(handover, dict) and handover not in found:
            found.append(handover)
    return found


def _handover_for_borehole(borehole_id: int) -> dict[str, Any] | None:
    borehole = _borehole_row(borehole_id)
    if borehole is not None:
        handover = borehole.get("交接")
        if isinstance(handover, dict):
            return handover
    return None


def _handover_for_log(log: dict[str, Any]) -> dict[str, Any] | None:
    for handover in _all_handovers():
        if int(handover.get("班报id", 0)) == int(log.get("id", 0)):
            return handover
    return None


def _match_handover(text: str) -> dict[str, Any] | None:
    text = str(text or "").strip()
    if not text:
        return None
    for handover in _all_handovers():
        if text in (
            str(handover.get("交接编号", "")),
            str(handover.get("handover_id", "")),
            str((handover.get("终孔回执") or {}).get("回执编号", "")),
            str((handover.get("审阅回执") or {}).get("回执编号", "")),
        ):
            return handover
    for row in store.rows(BOREHOLE_MODULE):
        receipt = row.get("终孔回执")
        if isinstance(receipt, dict) and text == str(receipt.get("回执编号", "")):
            handover = row.get("交接")
            if isinstance(handover, dict):
                return handover
        if text in (
            str(row.get("钻孔编号", "")),
            str(row.get("交接编号", "")),
        ):
            handover = row.get("交接")
            if isinstance(handover, dict):
                return handover
    return None


def _attach(handover: dict[str, Any], borehole: dict[str, Any], log: dict[str, Any]) -> None:
    borehole["交接"] = handover
    borehole["交接编号"] = handover["交接编号"]
    borehole["handover_id"] = handover["交接编号"]
    log["交接编号"] = handover["交接编号"]
    log["handover_id"] = handover["交接编号"]


def _ensure_review_receipt(
    handover: dict[str, Any],
    log: dict[str, Any],
    borehole: dict[str, Any] | None = None,
) -> dict[str, Any]:
    receipt = handover.get("审阅回执")
    if receipt is None:
        receipt = log.get("审阅回执")
    if receipt is None:
        receipt = _new_review_receipt(
            log, str(handover["交接编号"]), borehole)
    handover["审阅回执"] = receipt
    handover["review_receipt"] = receipt
    handover["审阅完成"] = True
    log["审阅回执"] = receipt
    log["review_receipt"] = receipt
    log["receipt"] = receipt
    log["交接编号"] = handover["交接编号"]
    log["handover_id"] = handover["交接编号"]
    return receipt


def _ensure_final_receipt(
    handover: dict[str, Any], borehole: dict[str, Any], log: dict[str, Any],
) -> dict[str, Any]:
    receipt = handover.get("终孔回执")
    if receipt is None:
        receipt = borehole.get("终孔回执")
    if receipt is None:
        receipt = _new_final_receipt(borehole, log, str(handover["交接编号"]))
    handover["终孔回执"] = receipt
    handover["final_receipt"] = receipt
    handover["终孔完成"] = True
    borehole["终孔回执"] = receipt
    borehole["终孔完成回执"] = receipt
    borehole["final_receipt"] = receipt
    borehole["receipt"] = receipt
    borehole["最后回次"] = handover["最后回次"]
    borehole["last_round"] = handover["最后回次"]
    borehole["last_log_id"] = handover["班报id"]
    borehole["交接编号"] = handover["交接编号"]
    borehole["handover_id"] = handover["交接编号"]
    return receipt


def _refresh(handover: dict[str, Any]) -> None:
    """把交接状态同步到两张回执和钻孔/班报记录。"""
    completed = bool(handover.get("终孔完成") and handover.get("审阅完成"))
    if completed:
        state = "已完成"
        handover["完成时间"] = handover.get("完成时间") or _now()
        handover["completed_at"] = handover["完成时间"]
    elif handover.get("终孔完成"):
        state = "待审阅"
    else:
        state = "待终孔"
    handover["交接状态"] = state
    handover["status"] = state
    handover["完成"] = completed
    handover["completed"] = completed
    handover["final_receipt"] = handover.get("终孔回执")
    handover["review_receipt"] = handover.get("审阅回执")

    final_receipt = handover.get("终孔回执")
    review_receipt = handover.get("审阅回执")
    if final_receipt is not None:
        review_id = (review_receipt or {}).get("回执编号")
        final_receipt["交接状态"] = state
        final_receipt["status"] = state
        final_receipt["交接完成"] = completed
        final_receipt["completed"] = completed
        final_receipt["审阅回执编号"] = review_id
        final_receipt["review_receipt_id"] = review_id
    if review_receipt is not None:
        review_receipt["交接状态"] = state
        review_receipt["status"] = state
        review_receipt["交接完成"] = completed
        review_receipt["completed"] = completed

    borehole = _borehole_row(int(handover.get("钻孔记录id", 0)))
    if borehole is not None:
        borehole["交接"] = handover
        borehole["交接编号"] = handover["交接编号"]
        borehole["handover_id"] = handover["交接编号"]
        borehole["交接完成"] = completed
        borehole["completed"] = completed
        if final_receipt is not None:
            borehole["终孔回执"] = final_receipt
            borehole["终孔完成回执"] = final_receipt
            borehole["final_receipt"] = final_receipt
            borehole["receipt"] = final_receipt
            borehole["最后回次"] = handover["最后回次"]
            borehole["last_round"] = handover["最后回次"]
            borehole["last_log_id"] = handover["班报id"]
    log = store.find(LOG_MODULE, int(handover.get("班报id", 0)))
    if log is not None:
        log["交接编号"] = handover["交接编号"]
        log["handover_id"] = handover["交接编号"]
        if review_receipt is not None:
            log["审阅回执"] = review_receipt
            log["review_receipt"] = review_receipt
            log["receipt"] = review_receipt


def _snapshot(value: Any) -> Any:
    return copy.deepcopy(value)


def _request_key(payload: dict[str, Any] | None) -> str | None:
    if not payload:
        return None
    for key in ("request_id", "idempotency_key", "Idempotency-Key", "幂等键"):
        value = payload.get(key)
        if value:
            return str(value)
    return None


def _check_request_key(
    key: str | None, fingerprint: str,
) -> ActionOutcome | None:
    """判定同一个幂等键是否被另一笔交接请求占用。

    键按「操作+目标」隔离：同一笔交接里终孔与审阅可以用同一个 trace 键，
    对同一条目的地重复使用只意味着幂等重试。只有同一个键被用于另一条
    目的地（另一钻孔、另一班报）时才拒绝，避免把回执串到别的记录上。
    """
    if not key:
        return None
    operation = fingerprint.split(":", 1)[0]
    scope = f"{operation}:{key}"
    seen = _REQUEST_KEYS.get(scope)
    if seen is not None and seen != fingerprint:
        return ActionOutcome(
            None,
            "同一幂等键已用于另一次交接请求，拒绝执行",
            ok=False,
            completed=False,
        )
    _REQUEST_KEYS[scope] = fingerprint
    return None


def finalize_borehole(
    borehole_id: int,
    payload: dict[str, Any] | None = None,
    request_key: str | None = None,
) -> ActionOutcome:
    """确认终孔：保持原有状态流转，同时签发绑定本孔末轮的终孔回执。"""
    with _LOCK:
        borehole = _borehole_row(borehole_id)
        if borehole is None:
            return ActionOutcome(
                None, f"钻孔档案 {borehole_id} 不存在或已归档", ok=False,
            )

        conflict = _check_request_key(
            request_key or _request_key(payload), f"finalize:{borehole_id}")
        if conflict is not None:
            return conflict

        if borehole.get("status") == SEALED:
            # 已封孔记录不参与交接，状态和回执都保持原样。
            return ActionOutcome(
                borehole,
                "钻孔档案已封孔，终孔状态保持不变",
                ok=False,
                completed=False,
            )

        # 与基类 run_action 一致的状态流转，保持既有输入输出。
        borehole["status"] = FINALIZED
        borehole["pending"] = True
        borehole["abnormal"] = False

        handover = _handover_for_borehole(borehole_id)
        if handover is None:
            log = last_log_for_borehole(str(borehole.get("钻孔编号", "")))
            if log is None:
                # 本孔还没有班报：终孔照常成立，但没有可交接的末轮记录。
                return ActionOutcome(
                    borehole, "钻孔档案已确认终孔", completed=True,
                )
            handover = _new_handover(borehole, log)
            _attach(handover, borehole, log)
        else:
            log = store.find(LOG_MODULE, int(handover.get("班报id", 0)))
            latest = last_log_for_borehole(str(borehole.get("钻孔编号", "")))
            if log is None or latest is None:
                return ActionOutcome(
                    borehole,
                    "终孔回执对应的末轮班报已不存在，需人工核对",
                    ok=False,
                    completed=bool(handover.get("完成")),
                )
            if int(latest.get("id", 0)) != int(log.get("id", 0)):
                # 已签发的回执绑定原末轮；末轮变化时不能悄悄改签。
                return ActionOutcome(
                    borehole,
                    "终孔回执已绑定原末轮班报，末轮记录发生变化需人工核对",
                    ok=False,
                    completed=bool(handover.get("完成")),
                )

        existed = handover.get("终孔回执") is not None
        if str(log.get("status")) == REVIEWED:
            _ensure_review_receipt(handover, log, borehole)
        receipt = _ensure_final_receipt(handover, borehole, log)
        _refresh(handover)

        return ActionOutcome(
            borehole,
            "钻孔档案已确认终孔",
            receipt=_snapshot(receipt),
            completed=True,
            idempotent=existed,
        )


def review_drilling_log(
    log_id: int,
    payload: dict[str, Any] | None = None,
    request_key: str | None = None,
) -> ActionOutcome:
    """审阅通过：末轮班报与终孔回执绑定，重复调用只返回已有回执。"""
    with _LOCK:
        log = store.find(LOG_MODULE, log_id)
        if log is None:
            return ActionOutcome(None, f"钻探记录 {log_id} 不存在或已归档", ok=False)

        conflict = _check_request_key(
            request_key or _request_key(payload), f"review:{log_id}")
        if conflict is not None:
            return conflict

        reference = _resolve_reference(payload)
        if reference.get("conflict"):
            return ActionOutcome(
                log, str(reference["conflict"]), ok=False, completed=False,
            )
        if reference.get("unknown_receipt"):
            return ActionOutcome(
                log,
                "终孔回执不存在或已失效，无法确认本次交接",
                ok=False,
                completed=False,
            )
        # 请求里显式带的目标也必须与 URL 上的班报一致，避免签错记录。
        if reference.get("log_id") not in (None, "") and int(reference["log_id"]) != int(log_id):
            return ActionOutcome(
                log,
                "交接引用中的班报与目标班报不一致，交接冲突",
                ok=False,
                completed=False,
            )
        if (
            reference.get("borehole") not in (None, "")
            and str(reference["borehole"]) != str(log.get("钻孔编号", ""))
        ):
            return ActionOutcome(
                log,
                "交接引用中的钻孔与班报所属钻孔不一致，交接冲突",
                ok=False,
                completed=False,
            )

        borehole = _borehole_of_log(log)
        sealed = borehole is not None and borehole.get("status") == SEALED
        last_log = last_log_for_borehole(str(log.get("钻孔编号", "")))
        is_last = last_log is not None and int(last_log.get("id", 0)) == int(log_id)
        handover = _handover_for_log(log)

        # 终孔回执只认本孔最后回次，不能把同项目其他钻孔的班报签了。
        if reference.get("handover") is not None:
            bound = reference["handover"]
            if not is_last:
                return ActionOutcome(
                    log,
                    "终孔回执对应的回次已不是本孔最后回次，交接冲突",
                    ok=False,
                    completed=False,
                )
            bound_log_id = int(bound.get("班报id", 0))
            if bound_log_id != int(log_id):
                # 回执绑定的是另一个回次：绝不改签，也不套用到本班报。
                return ActionOutcome(
                    log,
                    "终孔回执引用的末轮班报与目标班报不一致，交接冲突",
                    ok=False,
                    completed=False,
                )
            if handover is not None and handover is not bound:
                return ActionOutcome(
                    log,
                    "本孔末轮已存在另一张交接回执，交接冲突",
                    ok=False,
                    completed=False,
                )
            handover = bound

        if str(log.get("status")) == REVIEWED:
            if handover is not None:
                receipt = _ensure_review_receipt(handover, log, borehole)
                _refresh(handover)
                return ActionOutcome(
                    log,
                    "钻探记录已审阅",
                    receipt=_snapshot(receipt),
                    completed=True,
                    idempotent=True,
                )
            # 只有本孔已经建立交接（已终孔签发终孔回执，或带回执重试）时
            # 才补签审阅回执；普通审阅保持原有行为和字段不变。
            if (
                is_last
                and not sealed
                and borehole is not None
                and reference.get("handover") is not None
            ):
                handover = _new_handover(borehole, log)
                _attach(handover, borehole, log)
                receipt = _ensure_review_receipt(handover, log, borehole)
                _refresh(handover)
                return ActionOutcome(
                    log,
                    "钻探记录已审阅",
                    receipt=_snapshot(receipt),
                    completed=True,
                    idempotent=True,
                )
            # 早于本轮的已审阅班报：保持原状态，不追加回执。
            return ActionOutcome(
                log, "钻探记录已审阅", completed=True, idempotent=True,
            )

        # 与基类一致的状态流转，正常审阅的既有输入输出保持不变。
        log["status"] = REVIEWED
        log["pending"] = True
        log["abnormal"] = False

        if not is_last or sealed or borehole is None:
            # 早于末轮的班报、已封孔钻孔的末轮：正常审阅，但不进入终孔交接。
            return ActionOutcome(log, "钻探记录已审阅", completed=True)

        if handover is None:
            # 没有终孔交接的普通审阅：保持既有行为，等终孔时再建立交接。
            return ActionOutcome(log, "钻探记录已审阅", completed=True)

        receipt = _ensure_review_receipt(handover, log, borehole)
        _refresh(handover)
        return ActionOutcome(
            log,
            "钻探记录已审阅",
            receipt=_snapshot(receipt),
            completed=True,
        )


def _resolve_reference(payload: dict[str, Any] | None) -> dict[str, Any]:
    """解析调用方带来的终孔回执/交接引用，并做一致性校验。"""
    if not payload:
        return {}
    result: dict[str, Any] = {}
    receipt_keys = (
        "receipt", "handover_receipt", "终孔回执", "final_receipt",
        "receipt_id", "receipt_no", "final_receipt_id", "终孔回执编号",
        "handover", "handover_id", "handover_no", "交接编号", "回执编号",
    )
    supplied = any(payload.get(key) not in (None, "") for key in receipt_keys)
    queue: list[Any] = [payload.get(key) for key in (*receipt_keys, "result")]

    texts: list[str] = []
    while queue:
        raw = queue.pop(0)
        if isinstance(raw, dict):
            # 也接受把动作响应（含 receipt/entry）或钻孔档案整体当作回执传回来。
            for nested in (
                "receipt", "handover", "entry", "result",
                "final_receipt", "终孔回执", "交接",
            ):
                if isinstance(raw.get(nested), dict) and raw[nested] is not raw:
                    queue.append(raw[nested])
            handover = _match_handover(str(
                raw.get("交接编号") or raw.get("handover_id")
                or raw.get("handover_no") or raw.get("回执编号")
                or raw.get("receipt_id") or raw.get("receipt_no")
                or raw.get("终孔回执编号") or ""))
            if handover is not None:
                result["handover"] = handover
            for key, target in _FIELD_ALIASES:
                if raw.get(key) not in (None, ""):
                    result.setdefault(target, raw.get(key))
        elif isinstance(raw, str) and raw.strip():
            texts.append(raw.strip())

    for key, target in _FIELD_ALIASES:
        if payload.get(key) not in (None, ""):
            # 调用方显式给出的字段优先于回执里携带的字段，便于核对。
            result[target] = payload.get(key)

    for text in texts:
        handover = _match_handover(text)
        if handover is not None:
            result.setdefault("handover", handover)
            continue
        if "log_id" not in result and text.isdigit():
            result["log_id"] = int(text)

    handover = result.get("handover")
    if handover is None and supplied:
        # 带回执却没有签发记录：不能当成普通审阅蒙混过去。
        result["unknown_receipt"] = True
        return result
    if handover is not None:
        labels = {"log_id": "班报", "round": "回次", "borehole": "钻孔"}
        for key, bound in (
            ("log_id", handover.get("班报id")),
            ("round", handover.get("最后回次")),
            ("borehole", handover.get("钻孔编号")),
        ):
            provided = result.get(key)
            if provided in (None, ""):
                result[key] = bound
            elif str(provided) != str(bound):
                result["conflict"] = (
                    f"终孔回执与请求中的{labels[key]}不一致，交接冲突"
                )
                return result
    return result


def get_borehole_handover(borehole_id: int) -> dict[str, Any] | None:
    with _LOCK:
        return _snapshot(_handover_for_borehole(borehole_id))


def get_log_handover(log: dict[str, Any] | None) -> dict[str, Any] | None:
    with _LOCK:
        if not log:
            return None
        return _snapshot(_handover_for_log(log))


def get_handover(handover_id: str) -> dict[str, Any] | None:
    with _LOCK:
        handover = _match_handover(handover_id)
        return _snapshot(handover) if handover is not None else None


def get_handover_by_borehole_number(borehole_number: str) -> dict[str, Any] | None:
    with _LOCK:
        return _snapshot(_match_handover(str(borehole_number)))


def get_handover_by_log(log_id: int) -> dict[str, Any] | None:
    with _LOCK:
        log = store.find(LOG_MODULE, log_id)
        if log is None:
            return None
        return _snapshot(_handover_for_log(log))


def list_handovers(
    borehole: str | None = None,
    project: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    with _LOCK:
        items = _all_handovers()
        if borehole:
            items = [
                item for item in items
                if str(item.get("钻孔编号", "")) == borehole
            ]
        if project:
            items = [
                item for item in items
                if str(item.get("所属项目", "")) == project
            ]
        if status:
            items = [
                item for item in items
                if str(item.get("交接状态", "")) == status
            ]
        return [_snapshot(item) for item in items]


def reset_handover_state() -> None:
    """兼容旧测试辅助：交接状态随业务记录存放，这里清掉残留字段。"""
    with _LOCK:
        for row in store.rows(BOREHOLE_MODULE):
            for key in _HANDOVER_KEYS:
                row.pop(key, None)
        for row in store.rows(LOG_MODULE):
            for key in _LOG_HANDOVER_KEYS:
                row.pop(key, None)
        _REQUEST_KEYS.clear()
