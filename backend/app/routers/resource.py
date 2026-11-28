"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app import handover
from app.schemas import (
    ActionPayload,
    ActionResult,
    EntryPayload,
    HandoverActionPayload,
    PageResult,
)
from app.services import service_for

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


def _run_handover_action(
    module: str,
    entry_id: int,
    action: str,
    payload: ActionPayload | HandoverActionPayload | None,
    idempotency_key: str | None,
) -> ActionResult:
    extras: dict[str, Any] = {}
    if payload is not None:
        extras = payload.model_dump(
            exclude={"action", "remark"}, exclude_none=True)
    outcome = require_service(module).apply_action(
        entry_id,
        action,
        payload=extras or None,
        request_key=idempotency_key.strip() if idempotency_key else None,
    )
    return ActionResult(
        ok=outcome.ok and outcome.entry is not None,
        message=outcome.message,
        entry=outcome.entry,
        receipt=outcome.receipt,
        handover=outcome.handover,
        completed=outcome.completed,
        idempotent=outcome.idempotent,
    )


# 固定路径必须在 /{module} 之前注册，否则会被动态模块路径抢先匹配。
@router.get("/handover", response_model=dict)
def list_handover(
    borehole: str | None = Query(default=None, description="按钻孔编号过滤"),
    project: str | None = Query(default=None, description="按所属项目过滤"),
    status: str | None = Query(default=None, description="按交接状态过滤"),
) -> dict[str, Any]:
    """交接回执清单：一次交接对应一个钻孔的末轮记录。"""
    items = handover.list_handovers(
        borehole=borehole.strip() if borehole else None,
        project=project.strip() if project else None,
        status=status.strip() if status else None,
    )
    return {"items": items, "total": len(items)}


@router.get("/handover/{handover_id}", response_model=dict)
def get_handover(handover_id: str) -> dict[str, Any]:
    """按交接编号/回执编号回查这一次交接是否完成。"""
    item = handover.get_handover(handover_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"交接 {handover_id} 不存在")
    return item


@router.post("/borehole_record/{entry_id}/finalize", response_model=ActionResult)
def finalize_borehole_alias(
    entry_id: int,
    payload: HandoverActionPayload | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ActionResult:
    """「确认终孔」的显式入口：与动作接口同源，保留原有动作入口。"""
    return _run_handover_action(
        "borehole_record", entry_id, "确认终孔", payload, idempotency_key)


@router.post("/drilling_log/{entry_id}/review", response_model=ActionResult)
def review_drilling_log_alias(
    entry_id: int,
    payload: HandoverActionPayload | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ActionResult:
    """「审阅通过」的显式入口：可携带终孔回执继续交接。"""
    return _run_handover_action(
        "drilling_log", entry_id, "审阅通过", payload, idempotency_key)


@router.get("/{module}/{entry_id}/handover", response_model=dict)
def get_entry_handover(module: str, entry_id: int) -> dict[str, Any]:
    """从钻孔记录或钻探日志条目直接回查它的交接与回执。"""
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    item = None
    lookup = getattr(service, "handover_of", None)
    if callable(lookup):
        item = lookup(entry)
    if item is None and module == "borehole_record":
        item = handover.get_handover_by_borehole_number(str(entry.get("钻孔编号", "")))
    if item is None and module == "drilling_log":
        item = handover.get_handover_by_log(entry_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 暂无交接记录")
    return item


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(
    module: str,
    entry_id: int,
    payload: ActionPayload,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> ActionResult:
    # 原有入口只传 action：结果仍由 entry 是否为空决定，输出结构向后兼容。
    return _run_handover_action(
        module, entry_id,
        payload.action.strip(),
        payload,
        idempotency_key,
    )
