"""钻探日志领域服务"""
from __future__ import annotations

from typing import Any

from app import handover
from app.services.base import ActionOutcome, BaseModuleService


class DrillingLogService(BaseModuleService):
    MODULE = "drilling_log"
    ENTITY = "钻探记录"
    LIST_FIELDS = ["钻孔编号", "钻进回次", "进尺深度(m)", "岩芯采取率(%)", "钻进异常", "记录人", "记录时间", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "钻进回次", "进尺深度(m)"]
    STATUS_ORDER = ["待填写", "已填写", "已审阅", "需补充"]
    ACTION_RULES = {"提交日志": "已填写", "审阅通过": "已审阅", "退回补充": "需补充"}
    NEGATIVE_ACTIONS = []
    REVIEW_ACTION = "审阅通过"

    def apply_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
        request_key: str | None = None,
    ) -> ActionOutcome:
        if action == self.REVIEW_ACTION:
            outcome = handover.review_drilling_log(
                entry_id, payload=payload, request_key=request_key)
            outcome.handover = handover.get_log_handover(outcome.entry) if outcome.entry else None
            return outcome
        outcome = super().apply_action(entry_id, action)
        if outcome.entry is not None:
            outcome.handover = handover.get_log_handover(outcome.entry)
        return outcome

    def handover_of(self, entry: dict[str, Any] | None) -> dict[str, Any] | None:
        return handover.get_log_handover(entry) if entry else None
