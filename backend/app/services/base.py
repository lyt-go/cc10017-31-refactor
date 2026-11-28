"""模块服务基类：共享查询、登记、动作和统计骨架，业务差异留在各模块文件。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.store import store


@dataclass
class ActionOutcome:
    """一次动作执行的结果；entry/message 保持原有动作接口的输出契约。"""

    entry: dict[str, Any] | None
    message: str
    ok: bool = True
    receipt: dict[str, Any] | None = None
    handover: dict[str, Any] | None = None
    completed: bool | None = None
    idempotent: bool = False


class BaseModuleService:
    MODULE = ""
    ENTITY = ""
    LIST_FIELDS: list[str] = []
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return store.find(self.MODULE, entry_id)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def apply_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
        request_key: str | None = None,
    ) -> ActionOutcome:
        """执行动作并返回完整结果；需要回执的模块覆盖此方法。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return ActionOutcome(
                None, f"{self.ENTITY} {entry_id} 不存在或已归档", ok=False)
        target = self.ACTION_RULES.get(action)
        if target is None:
            return ActionOutcome(
                None,
                f"动作「{action}」不属于{self.MODULE}可执行范围",
                ok=False,
            )
        entry["status"] = target
        entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return ActionOutcome(entry, f"{self.ENTITY}已{action}")

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """保持原有二元返回契约，供已有调用方继续使用。"""
        outcome = self.apply_action(entry_id, action)
        return outcome.entry, outcome.message

    def domain_snapshot(self) -> dict[str, Any]:
        """返回本模块的状态统计与业务对象，供其他模块读取。"""
        rows = store.rows(self.MODULE)
        by_status = {
            status: sum(1 for row in rows if row.get("status") == status)
            for status in self.STATUS_ORDER
        }
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": f"{self.ENTITY}状态记录",
            "count": len(rows),
            "by_status": by_status,
            "abnormal": sum(1 for row in rows if row.get("abnormal")),
        }
