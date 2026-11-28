"""钻孔记录领域服务"""
from __future__ import annotations

from typing import Any

from app import handover
from app.services.base import ActionOutcome, BaseModuleService


class BoreholeRecordService(BaseModuleService):
    MODULE = "borehole_record"
    ENTITY = "钻孔档案"
    LIST_FIELDS = ["钻孔编号", "所属项目", "钻孔深度(m)", "孔口标高(m)", "地下水水位(m)", "钻探日期", "钻机型号", "备注说明"]
    REQUIRED_FIELDS = ["钻孔编号", "所属项目", "钻孔深度(m)"]
    STATUS_ORDER = ["待开孔", "钻进中", "已终孔", "已封孔"]
    ACTION_RULES = {"开始钻进": "钻进中", "确认终孔": "已终孔", "执行封孔": "已封孔"}
    NEGATIVE_ACTIONS = []
    FINALIZE_ACTION = "确认终孔"

    def apply_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
        request_key: str | None = None,
    ) -> ActionOutcome:
        if action == self.FINALIZE_ACTION:
            outcome = handover.finalize_borehole(
                entry_id, payload=payload, request_key=request_key)
            outcome.handover = handover.get_borehole_handover(entry_id)
            return outcome
        outcome = super().apply_action(entry_id, action)
        if outcome.entry is not None:
            outcome.handover = handover.get_borehole_handover(entry_id)
        return outcome

    def handover_of(self, entry: dict[str, Any] | None) -> dict[str, Any] | None:
        if not entry:
            return None
        return handover.get_borehole_handover(int(entry.get("id", 0)))
