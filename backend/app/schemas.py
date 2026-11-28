"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    receipt: dict[str, Any] | None = None
    handover: dict[str, Any] | None = None
    completed: bool | None = None
    idempotent: bool = False


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    # 交接引用字段随时间扩展，未列出的键原样透传给领域服务做校验。
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    # 交接/重试相关；不传时保持原有动作行为。
    request_id: str | None = None
    idempotency_key: str | None = None
    receipt: dict[str, Any] | None = None
    receipt_id: str | None = None
    handover_id: str | None = None
    log_id: int | None = None
    round: str | None = None
    borehole: str | None = None


class HandoverActionPayload(BaseModel):
    """交接显式入口的载荷：动作由路径固定，其余字段与动作接口一致。"""

    model_config = ConfigDict(extra="allow")

    action: str | None = None
    remark: str | None = None
    request_id: str | None = None
    idempotency_key: str | None = None
    receipt: dict[str, Any] | None = None
    receipt_id: str | None = None
    handover_id: str | None = None
    log_id: int | None = None
    round: str | None = None
    borehole: str | None = None


class HandoverListResult(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0
