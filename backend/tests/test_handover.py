"""钻孔终孔与末轮日志审阅交接回归测试。

覆盖场景：
* 终孔回执只绑定本孔最后一个回次，不跨孔、不跨项目签班报；
* 终孔与末轮审阅并发/重试时只产生一次交接，不重复记一轮已审阅；
* 断线重试返回确定的完成结果；
* 值班员凭终孔回执从「审阅通过」入口继续交接；
* 已封孔记录、早于本轮的已审阅班报保持原状态。
"""
from __future__ import annotations

import copy

import pytest
from fastapi.testclient import TestClient

from app import handover
from app.main import app
from app.services import service_for
from app.store import store

client = TestClient(app)

ZK_A1_ID = 1
ZK_A2_ID = 2
ZK_B1_ID = 3


@pytest.fixture(autouse=True)
def isolated_state():
    """每个用例重置仓库与交接注册表，保持示例数据原样。"""
    tables = store._tables
    snapshot = {name: copy.deepcopy(rows) for name, rows in tables.items()}
    handover.reset_handover_state()
    yield
    tables.clear()
    tables.update({name: copy.deepcopy(rows) for name, rows in snapshot.items()})
    handover.reset_handover_state()


def logs_of(borehole: str) -> list[dict]:
    return [row for row in store.rows("drilling_log") if row["钻孔编号"] == borehole]


def last_log(borehole: str) -> dict:
    return max(logs_of(borehole), key=lambda row: handover.round_number(row["钻进回次"]))


def action(module: str, entry_id: int, name: str, **extra):
    return client.post(
        f"/api/{module}/{entry_id}/actions",
        json={"action": name, **extra},
    )


class TestFinalReceiptBindsOwnBorehole:
    def test_final_receipt_uses_last_round_of_same_borehole(self):
        response = action("borehole_record", ZK_A1_ID, "确认终孔")
        data = response.json()
        assert data["ok"] is True
        final = last_log("ZK-A1")
        assert data["receipt"]["班报id"] == final["id"]
        assert data["receipt"]["最后回次"] == final["钻进回次"]
        assert data["receipt"]["钻孔编号"] == "ZK-A1"
        assert data["receipt"]["交接状态"] == "待审阅"
        assert data["receipt"]["交接完成"] is False

    def test_final_receipt_cannot_sign_another_boreholes_log(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        other_log = logs_of("ZK-A2")[0]
        response = action(
            "drilling_log", other_log["id"], "审阅通过",
            receipt=final,
        )
        data = response.json()
        assert data["ok"] is False
        assert "不一致" in data["message"]
        assert other_log["status"] == "已填写"
        assert "审阅回执" not in other_log

    def test_handover_is_one_per_borehole_last_round(self):
        action("borehole_record", ZK_A1_ID, "确认终孔")
        action("height" if False else "drilling_log", last_log("ZK-A1")["id"], "审阅通过")
        items = client.get("/api/handover?borehole=ZK-A1").json()["items"]
        assert len(items) == 1
        assert items[0]["最后回次"] == last_log("ZK-A1")["钻进回次"]


class TestConcurrentFinalizeAndReview:
    def test_review_with_receipt_resolves_single_handover(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        reviewed = action(
            "drilling_log", target["id"], "审阅通过",
            handover_id=final["交接编号"], request_id="duty-1",
        ).json()
        assert reviewed["ok"] is True
        assert reviewed["receipt"]["回执编号"] == f"SYH-{target['id']}"
        assert reviewed["handover"]["完成"] is True
        assert reviewed["handover"]["班报id"] == target["id"]

        handover_view = client.get(f"/api/handover/{final['交接编号']}").json()
        assert handover_view["终孔回执"]["班报id"] == handover_view["审阅回执"]["班报id"]
        assert handover_view["完成"] is True
        # 回执编号本身也能回查同一次交接。
        by_receipt = client.get(f"/api/handover/{final['回执编号']}").json()
        assert by_receipt["交接编号"] == final["交接编号"]

    def test_receipt_round_mismatch_is_rejected(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        response = action(
            "drilling_log", target["id"], "审阅通过",
            receipt=final, round="第1回次",
        ).json()
        assert response["ok"] is False
        assert "不一致" in response["message"]
        assert target["status"] == "需补充"

    def test_review_first_then_finalize_completes_same_handover(self):
        """审阅先落地、终孔后到时，终孔回执仍绑定该末轮并补记审阅回执。"""
        target = last_log("ZK-A1")
        reviewed = action("drilling_log", target["id"], "审阅通过").json()
        assert reviewed["ok"] is True
        # 普通审阅（尚无终孔交接）保持原行为：不追加回执字段。
        assert reviewed["receipt"] is None
        assert target["status"] == "已审阅"

        finalized = action("borehole_record", ZK_A1_ID, "确认终孔").json()
        assert finalized["ok"] is True
        assert finalized["receipt"]["班报id"] == target["id"]
        assert finalized["receipt"]["审阅回执编号"] == f"SYH-{target['id']}"
        assert finalized["receipt"]["交接完成"] is True

        items = client.get("/api/handover?borehole=ZK-A1").json()["items"]
        assert len(items) == 1
        assert items[0]["班报id"] == target["id"]
        assert items[0]["完成"] is True
        assert items[0]["审阅回执"]["班报id"] == target["id"]

    def test_retry_after_disconnect_returns_deterministic_result(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        before = len(logs_of("ZK-A1"))

        # 第一次请求服务端已经完成，但回执在链路上断了，客户端没收到。
        first = action(
            "drilling_log", target["id"], "审阅通过",
            handover_id=final["交接编号"], request_id="retry-A",
        ).json()
        # 接班人用同一回次重试，语义是「这次到底完成没有」。
        second = action(
            "drilling_log", target["id"], "审阅通过",
            handover_id=final["交接编号"], request_id="retry-A",
        ).json()

        assert first["ok"] is True and second["ok"] is True
        assert second["idempotent"] is True
        assert second["completed"] is True
        assert second["receipt"]["回执编号"] == first["receipt"]["回执编号"]
        assert second["handover"]["完成"] is True

        reviewed_now = [
            row for row in logs_of("ZK-A1")
            if row["id"] == target["id"] and row["status"] == "已审阅"
        ]
        assert len(reviewed_now) == 1
        assert len(logs_of("ZK-A1")) == before

    def test_repeated_finalize_is_idempotent(self):
        target = last_log("ZK-A1")
        before = len(logs_of("ZK-A1"))
        first = action(
            "borehole_record", ZK_A1_ID, "确认终孔", request_id="final-1",
        ).json()
        second = action(
            "borehole_record", ZK_A1_ID, "确认终孔", request_id="final-1",
        ).json()
        assert second["receipt"]["回执编号"] == first["receipt"]["回执编号"]
        assert second["receipt"]["班报id"] == target["id"]
        assert len(logs_of("ZK-A1")) == before

    def test_same_key_on_another_borehole_is_rejected(self):
        action("borehole_record", ZK_A1_ID, "确认终孔", request_id="op-key")
        response = action(
            "borehole_record", ZK_A2_ID, "确认终孔", request_id="op-key",
        ).json()
        assert response["ok"] is False
        assert "幂等键" in response["message"]
        assert store.find("borehole_record", ZK_A2_ID)["status"] == "钻进中"

    def test_same_key_on_another_log_is_rejected(self):
        action("borehole_record", ZK_A1_ID, "确认终孔", request_id="review-key")
        target = last_log("ZK-A1")
        first = action(
            "drilling_log", target["id"], "审阅通过", request_id="review-key",
        ).json()
        assert first["ok"] is True
        other_log = logs_of("ZK-A2")[0]
        response = action(
            "drilling_log", other_log["id"], "审阅通过", request_id="review-key",
        ).json()
        assert response["ok"] is False
        assert other_log["status"] == "已填写"

    def test_trace_key_shared_across_finalize_and_review(self):
        """同一条交接链路可以用同一个 trace 键贯穿终孔和审阅两步。"""
        target = last_log("ZK-A1")
        action("borehole_record", ZK_A1_ID, "确认终孔", request_id="trace-1")
        response = action(
            "drilling_log", target["id"], "审阅通过", request_id="trace-1",
        ).json()
        assert response["ok"] is True
        assert response["handover"]["完成"] is True
        items = client.get("/api/handover?borehole=ZK-A1").json()["items"]
        assert len(items) == 1

    def test_concurrent_requests_yield_one_review(self):
        """并发线程同时发起终孔和末轮审阅，最终只落一次交接。"""
        import threading

        target = last_log("ZK-A1")
        results: list[dict] = []
        barrier = threading.Barrier(8)

        def finalize():
            barrier.wait()
            results.append(action("borehole_record", ZK_A1_ID, "确认终孔").json())

        def review():
            barrier.wait()
            results.append(action("drilling_log", target["id"], "审阅通过").json())

        threads = [threading.Thread(target=finalize) for _ in range(4)]
        threads += [threading.Thread(target=review) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert all(item["ok"] for item in results)
        items = client.get("/api/handover?borehole=ZK-A1").json()["items"]
        assert len(items) == 1
        assert items[0]["完成"] is True
        assert items[0]["班报id"] == target["id"]
        assert len([row for row in logs_of("ZK-A1") if row["id"] == target["id"]]) == 1


class TestPreservedStates:
    def test_sealed_borehole_keeps_original_state(self):
        before = dict(store.find("borehole_record", ZK_B1_ID))
        response = action(
            "borehole_record", ZK_B1_ID, "确认终孔", request_id="sealed-1",
        ).json()
        assert response["ok"] is False
        assert response["completed"] is False
        after = store.find("borehole_record", ZK_B1_ID)
        assert after["status"] == "已封孔"
        assert "终孔回执" not in after
        assert before["status"] == after["status"]

    def test_sealed_borehole_last_log_not_rebound(self):
        sealed_log = last_log("ZK-B1")
        assert sealed_log["status"] == "已审阅"
        response = action("drilling_log", sealed_log["id"], "审阅通过").json()
        assert response["ok"] is True
        assert response["receipt"] is None
        assert "终孔回执" not in store.find("borehole_record", ZK_B1_ID)

    def test_earlier_reviewed_logs_keep_state(self):
        earlier = [row for row in logs_of("ZK-A1") if row["id"] in (1, 2)]
        assert earlier and all(row["status"] == "已审阅" for row in earlier)
        snapshots = {row["id"]: dict(row) for row in earlier}

        action("borehole_record", ZK_A1_ID, "确认终孔")
        action("drilling_log", last_log("ZK-A1")["id"], "审阅通过")

        for row in earlier:
            assert row["status"] == "已审阅"
            assert row["id"] not in {
                item["班报id"]
                for item in client.get("/api/handover?borehole=ZK-A1").json()["items"]
            }
            assert row.get("审阅回执") is None
            assert dict(row) == snapshots[row["id"]]

    def test_non_last_log_review_does_not_create_handover(self):
        earlier = logs_of("ZK-A1")[0]
        response = action("drilling_log", earlier["id"], "审阅通过").json()
        assert response["ok"] is True
        assert response["receipt"] is None
        assert client.get("/api/handover?borehole=ZK-A1").json()["total"] == 0


class TestHandoverReadback:
    def test_readback_from_borehole_and_log_entries(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        action("drilling_log", target["id"], "审阅通过", receipt=final)

        from_bh = client.get(f"/api/borehole_record/{ZK_A1_ID}/handover").json()
        from_log = client.get(f"/api/drilling_log/{target['id']}/handover").json()
        assert from_bh["交接编号"] == final["交接编号"]
        assert from_log["交接编号"] == final["交接编号"]
        assert from_bh["完成"] is True and from_log["完成"] is True
        assert from_bh["终孔回执"]["班报id"] == target["id"]
        assert from_log["审阅回执"]["班报id"] == target["id"]

    def test_handover_list_filters(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        action("drilling_log", target["id"], "审阅通过", receipt=final)
        assert client.get("/api/handover?project=PROJ-0001").json()["total"] == 1
        assert client.get("/api/handover?status=已完成").json()["total"] == 1
        assert client.get("/api/handover?borehole=ZK-B1").json()["total"] == 0

    def test_explicit_finalize_and_review_endpoints(self):
        finalized = client.post(f"/api/borehole_record/{ZK_A1_ID}/finalize").json()
        assert finalized["ok"] is True
        target = last_log("ZK-A1")
        reviewed = client.post(
            f"/api/drilling_log/{target['id']}/review",
            json={"receipt_id": finalized["receipt"]["回执编号"], "request_id": "alias-1"},
        ).json()
        assert reviewed["ok"] is True
        assert reviewed["handover"]["完成"] is True
        retry = client.post(
            f"/api/drilling_log/{target['id']}/review",
            json={"receipt_id": finalized["receipt"]["回执编号"], "request_id": "alias-1"},
        ).json()
        assert retry["idempotent"] is True

    def test_unknown_receipt_is_rejected_not_treated_as_plain_review(self):
        target = last_log("ZK-A1")
        response = action(
            "drilling_log", target["id"], "审阅通过",
            receipt={"回执编号": "ZKH-not-real", "班报id": target["id"]},
        ).json()
        assert response["ok"] is False
        assert "回执" in response["message"]
        assert target["status"] == "需补充"

    def test_explicit_log_id_mismatch_is_rejected(self):
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        response = action(
            "drilling_log", target["id"], "审阅通过",
            receipt_id=final["回执编号"], log_id=target["id"] + 99,
        ).json()
        assert response["ok"] is False
        assert "班报" in response["message"]
        assert target["status"] == "需补充"

    def test_unknown_handover_is_404(self):
        response = client.get("/api/handover/HJ-missing")
        assert response.status_code == 404


class TestBoreholeAndLogConsistency:
    def test_borehole_and_log_reference_same_round(self):
        finalized = action("borehole_record", ZK_A1_ID, "确认终孔").json()
        target = last_log("ZK-A1")
        reviewed = action("drilling_log", target["id"], "审阅通过").json()

        borehole = client.get(f"/api/borehole_record/{ZK_A1_ID}").json()
        log = client.get(f"/api/drilling_log/{target['id']}").json()

        assert borehole["status"] == "已终孔"
        assert borehole["最后回次"] == log["钻进回次"]
        assert borehole["终孔回执"]["班报id"] == log["id"]
        assert log["status"] == "已审阅"
        assert log["交接编号"] == borehole["终孔回执"]["交接编号"]
        assert reviewed["handover"]["班报id"] == finalized["receipt"]["班报id"]

    def test_other_borehole_untouched(self):
        before_a2 = [dict(row) for row in store.rows("drilling_log") if row["钻孔编号"] == "ZK-A2"]
        before_bh = dict(store.find("borehole_record", ZK_A2_ID))

        action("borehole_record", ZK_A1_ID, "确认终孔")
        action("drilling_log", last_log("ZK-A1")["id"], "审阅通过")
        action("drilling_log", last_log("ZK-A1")["id"], "审阅通过")

        after_a2 = [dict(row) for row in store.rows("drilling_log") if row["钻孔编号"] == "ZK-A2"]
        after_bh = dict(store.find("borehole_record", ZK_A2_ID))
        assert after_a2 == before_a2
        assert after_bh == before_bh
        assert client.get("/api/handover?borehole=ZK-A2").json()["total"] == 0


class TestExistingBehaviour:
    def test_plain_review_keeps_existing_contract(self):
        log = logs_of("ZK-A2")[0]
        response = action("drilling_log", log["id"], "审阅通过").json()
        assert response["ok"] is True
        assert response["message"] == "钻探记录已审阅"
        assert response["entry"]["status"] == "已审阅"
        assert response["receipt"] is None
        assert response["handover"] is None

    def test_plain_review_of_last_round_before_finalize_keeps_fields(self):
        target = last_log("ZK-A1")
        response = action("drilling_log", target["id"], "审阅通过").json()
        assert response["ok"] is True
        assert response["receipt"] is None
        assert "审阅回执" not in target
        assert "交接编号" not in target
        assert client.get("/api/handover?borehole=ZK-A1").json()["total"] == 0

    def test_duty_handover_uses_existing_review_receipt(self):
        """回执重试已生成审阅回执后，值班员再走审阅入口只沿用该回执。"""
        final = action("borehole_record", ZK_A1_ID, "确认终孔").json()["receipt"]
        target = last_log("ZK-A1")
        first = action(
            "drilling_log", target["id"], "审阅通过",
            handover_id=final["交接编号"], request_id="shift-1",
        ).json()
        first_receipt_id = first["receipt"]["回执编号"]

        duty = action(
            "drilling_log", target["id"], "审阅通过",
            receipt=final, request_id="shift-2",
        ).json()
        assert duty["ok"] is True
        assert duty["receipt"]["回执编号"] == first_receipt_id
        assert duty["handover"]["完成"] is True
        assert duty["handover"]["审阅回执"]["回执编号"] == first_receipt_id
        items = client.get("/api/handover?borehole=ZK-A1").json()["items"]
        assert len(items) == 1

    def test_plain_finalize_keeps_existing_contract(self):
        response = action("borehole_record", ZK_A2_ID, "确认终孔").json()
        assert response["ok"] is True
        assert response["message"] == "钻孔档案已确认终孔"
        assert response["entry"]["status"] == "已终孔"

    def test_unknown_action_still_rejected(self):
        response = action("borehole_record", ZK_A1_ID, "不存在的动作").json()
        assert response["ok"] is False
        assert "不属于" in response["message"]

    def test_missing_entry_still_404_like(self):
        response = action("drilling_log", 999, "审阅通过").json()
        assert response["ok"] is False
        assert "不存在" in response["message"]
