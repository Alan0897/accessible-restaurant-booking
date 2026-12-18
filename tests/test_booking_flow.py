"""端對端流程測試（unittest + Flask test client + 暫存 SQLite）。

執行方式（於專案根目錄）：
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from database import (  # noqa: E402
    AVAILABLE_SEATS,
    DEFAULT_REGULAR_SEAT,
    DEFAULT_WHEELCHAIR_SEAT,
    SETTINGS_FIELDS,
    TIME_SLOTS,
    get_settings,
    init_db,
    normalize_phone,
)
from notifications import CHANNELS, EVENT_LABELS, dispatch_notification  # noqa: E402

STAFF_USER = "staff"
STAFF_PASS = "1234"


def tomorrow_iso(offset: int = 1) -> str:
    return (date.today() + timedelta(days=offset)).isoformat()


def today_iso() -> str:
    return date.today().isoformat()


class BaseCase(unittest.TestCase):
    seed_demo = True

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="mori_test_")
        self.db_path = os.path.join(self.tmpdir, "test_restaurant.db")
        self.app = create_app(db_path=self.db_path, seed_demo=self.seed_demo)
        self.app.config.update(TESTING=True)
        self.customer = self.app.test_client()
        self.staff = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ---- helpers ---------------------------------------------------------

    def login_staff(self, client=None):
        c = client or self.staff
        resp = c.post("/staff/login", data={"username": STAFF_USER, "password": STAFF_PASS})
        self.assertEqual(resp.status_code, 302, resp.get_data(as_text=True)[:200])
        return c

    def staff_list(self, **params):
        resp = self.staff.get("/api/staff/reservations", query_string=params)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return resp.get_json()

    def find_by_code(self, code: str, **params) -> dict:
        for res in self.staff_list(**params)["reservations"]:
            if res["booking_code"] == code:
                return res
        self.fail(f"找不到訂位 {code}")

    def valid_payload(self, **overrides) -> dict:
        payload = {
            "customer_name": "測試顧客",
            "phone": "0988-123-456",
            "dining_date": tomorrow_iso(2),
            "time_slot": "12:00",
            "party_size": 2,
            "has_wheelchair": False,
            "accessibility_tags": ["需要桌下淨高空間"],
            "accessibility_notes": "自動化測試建立",
        }
        payload.update(overrides)
        return payload

    def create_reservation(self, **overrides) -> dict:
        resp = self.customer.post("/api/reservations", json=self.valid_payload(**overrides))
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()["reservation"]

    def get_notifications(self, res_id: int) -> list[dict]:
        resp = self.staff.get(f"/api/staff/reservations/{res_id}/notifications")
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()["notifications"]


class BookingFlowTests(BaseCase):
    # ------------------------------------------------------------------
    # 情境 1：輪椅訂位 → 店員確認原時段
    # ------------------------------------------------------------------
    def test_01_wheelchair_confirm_original_slot(self):
        self.login_staff()
        res = self.find_by_code("RES-1001")
        self.assertEqual(res["status"], "PENDING")
        self.assertTrue(res["has_wheelchair"])
        self.assertEqual(res["wheelchair_count"], 1)
        self.assertTrue(res["query_token"])
        self.assertEqual(res["status_url"], f"/r/{res['query_token']}")

        # 輪椅訂位不可安排非友善座位
        bad = self.staff.post(
            f"/api/staff/reservations/{res['id']}/confirm",
            json={"assigned_seat": "B1 一樓一般窗邊四人座"},
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.get_json()["code"], "SEAT_NOT_ACCESSIBLE")
        self.assertEqual(self.find_by_code("RES-1001")["status"], "PENDING")

        # 確認原時段並安排友善座位 A2
        ok = self.staff.post(
            f"/api/staff/reservations/{res['id']}/confirm",
            json={"assigned_seat": "A2 一樓輪椅友善雙人併桌", "staff_note": "已為您保留 A2，輪椅可直接靠桌。"},
        )
        self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))
        updated = ok.get_json()["reservation"]
        self.assertEqual(updated["status"], "CONFIRMED")
        self.assertEqual(updated["assigned_seat"], "A2 一樓輪椅友善雙人併桌")
        self.assertTrue(updated["confirmed_at"])
        self.assertEqual(updated["dining_date"], res["dining_date"])
        self.assertEqual(updated["time_slot"], res["time_slot"])
        self.assertEqual(updated["staff_note"], "已為您保留 A2，輪椅可直接靠桌。")

        # 顧客透過專屬 Token 讀取，不需登入
        by_token = self.customer.get(f"/api/reservations/by-token/{res['query_token']}")
        self.assertEqual(by_token.status_code, 200)
        self.assertEqual(by_token.get_json()["reservation"]["status"], "CONFIRMED")
        page = self.customer.get(f"/r/{res['query_token']}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("無障礙", page.get_data(as_text=True))

        # 通知紀錄：created + confirmed，皆為模擬簡訊
        notifs = self.get_notifications(res["id"])
        events = [n["event"] for n in notifs]
        self.assertIn("created", events)
        self.assertIn("confirmed", events)
        for n in notifs:
            self.assertEqual(n["channel"], "sms")
            self.assertEqual(n["status"], "mocked")
            self.assertIn(n["event"], EVENT_LABELS)
        confirmed_note = next(n for n in notifs if n["event"] == "confirmed")
        self.assertIn("RES-1001", confirmed_note["message"])
        self.assertIn(f"/r/{res['query_token']}", confirmed_note["message"])

        # 已確認後不可再次確認（嚴格狀態機）
        again = self.staff.post(
            f"/api/staff/reservations/{res['id']}/confirm", json={"assigned_seat": "A1 一樓輪椅友善四人桌"}
        )
        self.assertEqual(again.status_code, 409)
        body = again.get_json()
        self.assertEqual(body["code"], "INVALID_STATE_TRANSITION")
        self.assertEqual(body["current_status"], "CONFIRMED")

        # 店員可取消已確認訂位
        cancel = self.staff.post(
            f"/api/staff/reservations/{res['id']}/cancel",
            json={"staff_note": "臨時包場，需取消訂位。"},
        )
        self.assertEqual(cancel.status_code, 200)
        cancelled = cancel.get_json()["reservation"]
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertEqual(cancelled["cancelled_by"], "staff")
        self.assertTrue(cancelled["cancelled_at"])
        self.assertEqual(cancelled["staff_note"], "臨時包場，需取消訂位。")
        self.assertIn("cancelled_by_staff", [n["event"] for n in self.get_notifications(res["id"])])

    # ------------------------------------------------------------------
    # 情境 2：替代時段 → 顧客接受
    # ------------------------------------------------------------------
    def test_02_alternative_accept(self):
        self.login_staff()
        res = self.find_by_code("RES-1002")
        self.assertEqual(res["status"], "ALTERNATIVE_OFFERED")
        old_date, old_time = res["dining_date"], res["time_slot"]
        new_date, new_time = res["suggested_date"], res["suggested_time"]
        self.assertTrue(new_date)
        self.assertEqual(new_time, "18:00")
        self.assertNotEqual((old_date, old_time), (new_date, new_time))

        # 錯誤 Token 被拒絕，且狀態不變
        bad = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "accept", "token": "wrong-token"},
        )
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(bad.get_json()["code"], "INVALID_TOKEN")

        # 接受替代時段
        ok = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "accept", "token": res["query_token"]},
        )
        self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))
        updated = ok.get_json()["reservation"]
        self.assertEqual(updated["status"], "CONFIRMED")
        self.assertEqual(updated["dining_date"], new_date)
        self.assertEqual(updated["time_slot"], new_time)
        self.assertTrue(updated["accepted_at"])
        self.assertTrue(updated["confirmed_at"])
        self.assertEqual(updated["suggested_date"], "")
        self.assertEqual(updated["suggested_time"], "")
        self.assertEqual(updated["assigned_seat"], "A1 一樓輪椅友善四人桌")

        events = [n["event"] for n in self.get_notifications(res["id"])]
        self.assertIn("alternative_accepted", events)

        # 接受後不可再接受或取消（已確認可取消，但非替代回覆）
        again = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "accept", "token": res["query_token"]},
        )
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.get_json()["current_status"], "CONFIRMED")

    # ------------------------------------------------------------------
    # 情境 3：替代時段 → 顧客拒絕 → 取消（附原因）
    # ------------------------------------------------------------------
    def test_03_alternative_reject_cancels(self):
        self.login_staff()
        res = self.find_by_code("RES-1002")

        bad_action = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "maybe", "token": res["query_token"]},
        )
        self.assertEqual(bad_action.status_code, 400)
        self.assertEqual(bad_action.get_json()["code"], "INVALID_ACTION")

        reject = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "cancel", "token": res["query_token"]},
        )
        self.assertEqual(reject.status_code, 200, reject.get_data(as_text=True))
        updated = reject.get_json()["reservation"]
        self.assertEqual(updated["status"], "CANCELLED")
        self.assertEqual(updated["cancel_reason"], "無法配合替代時段")
        self.assertEqual(updated["cancelled_by"], "customer")
        self.assertTrue(updated["cancelled_at"])
        self.assertEqual(updated["suggested_time"], "")
        self.assertEqual(updated["assigned_seat"], "")

        events = [n["event"] for n in self.get_notifications(res["id"])]
        self.assertIn("cancelled_by_customer", events)

        # 終止狀態：不可再接受、取消或由店員操作
        accept_after = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "accept", "token": res["query_token"]},
        )
        self.assertEqual(accept_after.status_code, 409)
        self.assertEqual(accept_after.get_json()["current_status"], "CANCELLED")
        cancel_after = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "cancel", "token": res["query_token"]},
        )
        self.assertEqual(cancel_after.status_code, 409)
        staff_cancel_after = self.staff.post(
            f"/api/staff/reservations/{res['id']}/cancel", json={"staff_note": "test"}
        )
        self.assertEqual(staff_cancel_after.status_code, 409)
        staff_confirm_after = self.staff.post(
            f"/api/staff/reservations/{res['id']}/confirm", json={}
        )
        self.assertEqual(staff_confirm_after.status_code, 409)

    # ------------------------------------------------------------------
    # 情境 4：全時段無法安排（UNAVAILABLE 終止狀態）
    # ------------------------------------------------------------------
    def test_04_unavailable_terminal_state(self):
        self.login_staff()
        res = self.find_by_code("RES-1004")
        self.assertEqual(res["status"], "PENDING")
        self.assertFalse(res["has_wheelchair"])

        ok = self.staff.post(
            f"/api/staff/reservations/{res['id']}/unavailable",
            json={"staff_note": "當日包場，全時段無法安排，敬請見諒。"},
        )
        self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))
        updated = ok.get_json()["reservation"]
        self.assertEqual(updated["status"], "UNAVAILABLE")
        self.assertEqual(updated["staff_note"], "當日包場，全時段無法安排，敬請見諒。")
        self.assertEqual(updated["assigned_seat"], "")

        events = [n["event"] for n in self.get_notifications(res["id"])]
        self.assertIn("unavailable", events)

        # 不可再確認／提供替代／店員取消
        for path, payload in [
            ("confirm", {}),
            ("suggest", {"suggested_date": tomorrow_iso(1), "suggested_time": "18:00"}),
            ("unavailable", {"staff_note": "第二次"}),
            ("cancel", {"staff_note": "嘗試取消"}),
        ]:
            resp = self.staff.post(f"/api/staff/reservations/{res['id']}/{path}", json=payload)
            self.assertEqual(resp.status_code, 409, f"{path} 應回 409，實得 {resp.status_code}")
            self.assertEqual(resp.get_json()["code"], "INVALID_STATE_TRANSITION")

        # 顧客也不能取消／接受已無法安排的訂位
        for action in ("accept", "cancel"):
            resp = self.customer.post(
                f"/api/reservations/{res['booking_code']}/respond",
                json={"action": action, "token": res["query_token"]},
            )
            self.assertEqual(resp.status_code, 409)

        # 顧客可用手機查詢（正規化）
        lookup = self.customer.get("/api/reservations/lookup", query_string={"q": "0955-666-777"})
        self.assertEqual(lookup.status_code, 200)
        codes = [r["booking_code"] for r in lookup.get_json()["reservations"]]
        self.assertIn("RES-1004", codes)

    # ------------------------------------------------------------------
    # 情境 5：一般無輪椅訂位完整流程 + 專屬連結重訪 + 查詢入口
    # ------------------------------------------------------------------
    def test_05_regular_booking_link_revisit_and_lookup(self):
        self.login_staff()
        booking = self.create_reservation(
            customer_name="一般顧客",
            phone="0988-123-456",
            dining_date=tomorrow_iso(2),
            time_slot="12:30",
            party_size=3,
            has_wheelchair=False,
            accessibility_notes="靠窗佳",
        )
        code = booking["booking_code"]
        token = booking["query_token"]
        self.assertEqual(booking["status"], "PENDING")
        self.assertFalse(booking["has_wheelchair"])
        self.assertEqual(booking["wheelchair_count"], 0)
        self.assertTrue(token)
        self.assertEqual(booking["status_url"], f"/r/{token}")

        # 重訪專屬連結（免登入）
        revisit = self.customer.get(f"/api/reservations/by-token/{token}")
        self.assertEqual(revisit.status_code, 200)
        self.assertEqual(revisit.get_json()["reservation"]["booking_code"], code)
        page = self.customer.get(f"/r/{token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'data-initial-token="{token}"', page.get_data(as_text=True))

        # 查詢入口：手機（含符號）與編號（小寫）都能找到
        by_phone = self.customer.get("/api/reservations/lookup", query_string={"q": "0988-123-456"})
        self.assertEqual(by_phone.status_code, 200)
        self.assertIn(code, [r["booking_code"] for r in by_phone.get_json()["reservations"]])
        by_code = self.customer.get("/api/reservations/lookup", query_string={"q": code.lower()})
        self.assertEqual(by_code.status_code, 200)
        self.assertEqual(by_code.get_json()["reservations"][0]["booking_code"], code)

        # 篩選：僅輪椅不包含一般訂位；輪椅 filter 參數可精確篩選
        wc_list = self.staff_list(wheelchair=1)["reservations"]
        self.assertNotIn(code, [r["booking_code"] for r in wc_list])
        self.assertTrue(all(r["has_wheelchair"] for r in wc_list))
        pending_list = self.staff_list(status="PENDING")["reservations"]
        self.assertIn(code, [r["booking_code"] for r in pending_list])

        # 店員確認原時段：一般訂位預設帶入一般座位，不可強制輪椅友善以外限制
        confirm = self.staff.post(f"/api/staff/reservations/{booking['id']}/confirm", json={})
        self.assertEqual(confirm.status_code, 200, confirm.get_data(as_text=True))
        confirmed = confirm.get_json()["reservation"]
        self.assertEqual(confirmed["status"], "CONFIRMED")
        self.assertEqual(confirmed["assigned_seat"], DEFAULT_REGULAR_SEAT)
        self.assertTrue(confirmed["confirmed_at"])

        # 再次重訪連結取得最新狀態
        revisit2 = self.customer.get(f"/api/reservations/by-token/{token}")
        self.assertEqual(revisit2.get_json()["reservation"]["status"], "CONFIRMED")

        # 通知有 created 與 confirmed
        events = [n["event"] for n in self.get_notifications(booking["id"])]
        self.assertIn("created", events)
        self.assertIn("confirmed", events)

        # 一般訂位可指定輪椅友善座位（如同行親友需要）
        booking2 = self.create_reservation(phone="0988-123-457", has_wheelchair=False)
        confirm2 = self.staff.post(
            f"/api/staff/reservations/{booking2['id']}/confirm",
            json={"assigned_seat": DEFAULT_WHEELCHAIR_SEAT},
        )
        self.assertEqual(confirm2.status_code, 200)
        self.assertEqual(confirm2.get_json()["reservation"]["assigned_seat"], DEFAULT_WHEELCHAIR_SEAT)

        # 查無資料 / 空查詢
        not_found = self.customer.get("/api/reservations/lookup", query_string={"q": "0000"})
        self.assertEqual(not_found.status_code, 404)
        empty = self.customer.get("/api/reservations/lookup", query_string={"q": "   "})
        self.assertEqual(empty.status_code, 400)

    # ------------------------------------------------------------------
    # 店員更新替代時段（回覆前可更新）
    # ------------------------------------------------------------------
    def test_06_staff_update_alternative_before_reply(self):
        self.login_staff()
        res = self.find_by_code("RES-1002")
        new_date = tomorrow_iso(2)
        bad_same = self.staff.post(
            f"/api/staff/reservations/{res['id']}/suggest",
            json={"suggested_date": res["dining_date"], "suggested_time": res["time_slot"], "assigned_seat": "A2 一樓輪椅友善雙人併桌"},
        )
        self.assertEqual(bad_same.status_code, 400)
        self.assertEqual(bad_same.get_json()["field"], "suggested_time")

        past_suggest = self.staff.post(
            f"/api/staff/reservations/{res['id']}/suggest",
            json={"suggested_date": (date.today() - timedelta(days=1)).isoformat(), "suggested_time": "18:00"},
        )
        self.assertEqual(past_suggest.status_code, 400)

        bad_seat = self.staff.post(
            f"/api/staff/reservations/{res['id']}/suggest",
            json={"suggested_date": new_date, "suggested_time": "18:00", "assigned_seat": "B2 二樓靜謐雙人／四人座"},
        )
        self.assertEqual(bad_seat.status_code, 400)
        self.assertEqual(bad_seat.get_json()["code"], "SEAT_NOT_ACCESSIBLE")

        ok = self.staff.post(
            f"/api/staff/reservations/{res['id']}/suggest",
            json={
                "suggested_date": new_date,
                "suggested_time": "18:00",
                "assigned_seat": "A3 一樓入口寬敞四人桌",
                "staff_note": "改為隔日 18:00，保留 A3 入口寬敞桌。",
            },
        )
        self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))
        updated = ok.get_json()["reservation"]
        self.assertEqual(updated["status"], "ALTERNATIVE_OFFERED")
        self.assertEqual(updated["suggested_date"], new_date)
        self.assertEqual(updated["suggested_time"], "18:00")
        self.assertEqual(updated["assigned_seat"], "A3 一樓入口寬敞四人桌")
        self.assertEqual(updated["dining_date"], res["dining_date"])  # 原期望時段不變

        notifs = self.get_notifications(res["id"])
        alt_events = [n for n in notifs if n["event"] == "alternative_offered"]
        self.assertGreaterEqual(len(alt_events), 2)  # seed + 更新
        self.assertIn("A3", alt_events[0]["message"])

        # 成功更新後顧客接受，最終時段與座位為更新後內容
        accept = self.customer.post(
            f"/api/reservations/{res['booking_code']}/respond",
            json={"action": "accept", "token": res["query_token"]},
        )
        self.assertEqual(accept.status_code, 200)
        accepted = accept.get_json()["reservation"]
        self.assertEqual(accepted["dining_date"], new_date)
        self.assertEqual(accepted["time_slot"], "18:00")
        self.assertEqual(accepted["assigned_seat"], "A3 一樓入口寬敞四人桌")

        # 已確認後不可再更新替代時段
        after = self.staff.post(
            f"/api/staff/reservations/{res['id']}/suggest",
            json={"suggested_date": new_date, "suggested_time": "19:30", "assigned_seat": "A1 一樓輪椅友善四人桌"},
        )
        self.assertEqual(after.status_code, 409)

    # ------------------------------------------------------------------
    # 篩選、統計、授權、狀態機守門
    # ------------------------------------------------------------------
    def test_07_filters_stats_auth_and_guards(self):
        # 未登入：頁面導向登入、API 回 401 JSON
        page = self.staff.get("/staff")
        self.assertEqual(page.status_code, 302)
        self.assertIn("/staff/login", page.headers["Location"])
        unauth = self.staff.get("/api/staff/reservations")
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(unauth.get_json()["code"], "UNAUTHORIZED")
        for method, path in [
            ("post", "/api/staff/reservations/1/confirm"),
            ("post", "/api/staff/reservations/1/suggest"),
            ("post", "/api/staff/reservations/1/unavailable"),
            ("post", "/api/staff/reservations/1/cancel"),
            ("get", "/api/staff/settings"),
            ("post", "/api/staff/demo/reset"),
        ]:
            resp = getattr(self.staff, method)(path, json={} if method == "post" else None)
            self.assertEqual(resp.status_code, 401, f"{path} 未登入應回 401")

        # 錯誤帳密
        bad_login = self.staff.post("/staff/login", data={"username": "staff", "password": "wrong"})
        self.assertEqual(bad_login.status_code, 401)
        bad_login_json = self.staff.post("/staff/login", json={"username": "staff", "password": "wrong"})
        self.assertEqual(bad_login_json.status_code, 401)
        self.assertEqual(bad_login_json.get_json()["code"], "INVALID_CREDENTIALS")

        # JSON 登入成功
        good_json = self.staff.post("/staff/login", json={"username": STAFF_USER, "password": STAFF_PASS})
        self.assertEqual(good_json.status_code, 200)
        self.assertEqual(good_json.get_json()["redirect"], "/staff")

        all_data = self.staff_list()
        self.assertEqual(len(all_data["reservations"]), 6)
        stats = all_data["stats"]
        self.assertEqual(stats["total"], 6)
        self.assertEqual(stats["pending"], 2)  # 1001, 1004
        self.assertEqual(stats["alternative_offered"], 1)  # 1002
        self.assertEqual(stats["confirmed"], 1)  # 1003
        self.assertEqual(stats["unavailable"], 1)  # 1005
        self.assertEqual(stats["cancelled"], 1)  # 1006
        self.assertEqual(stats["wheelchair_active"], 3)  # 1001 待確認、1002 等回覆、1003 已確認（1005 無法安排為終止狀態）

        # 排序：待確認優先，其次等待回覆、已確認、無法安排、已取消
        self.assertEqual(all_data["reservations"][0]["status"], "PENDING")
        self.assertEqual(all_data["reservations"][-1]["status"], "CANCELLED")

        # 日期篩選（RES-1006 為 day_after，其他皆 tomorrow）
        day_after_list = self.staff_list(date=tomorrow_iso(2))
        self.assertEqual([r["booking_code"] for r in day_after_list["reservations"]], ["RES-1006"])
        self.assertEqual(day_after_list["stats"]["total"], 1)
        bad_filter = self.staff.get("/api/staff/reservations", query_string={"status": "BOGUS"})
        self.assertEqual(bad_filter.status_code, 400)
        bad_date = self.staff.get("/api/staff/reservations", query_string={"date": "2026/01/01"})
        self.assertEqual(bad_date.status_code, 400)

        # 狀態機守門
        res1002 = self.find_by_code("RES-1002")
        res1001 = self.find_by_code("RES-1001")
        res1003 = self.find_by_code("RES-1003")
        res1005 = self.find_by_code("RES-1005")
        res1006 = self.find_by_code("RES-1006")

        cases = [
            ("confirm", res1002, {}),
            ("confirm", res1003, {}),
            ("confirm", res1005, {}),
            ("confirm", res1006, {}),
            ("unavailable", res1002, {}),
            ("cancel", res1001, {}),
            ("cancel", res1005, {}),
            ("suggest", res1003, {"suggested_date": tomorrow_iso(1), "suggested_time": "18:00"}),
            ("suggest", res1005, {"suggested_date": tomorrow_iso(1), "suggested_time": "18:00"}),
            ("unavailable", res1003, {}),
        ]
        for action, res, payload in cases:
            resp = self.staff.post(f"/api/staff/reservations/{res['id']}/{action}", json=payload)
            self.assertEqual(resp.status_code, 409, f"{action} on {res['booking_code']} ({res['status']}) 應回 409")
            body = resp.get_json()
            self.assertEqual(body["code"], "INVALID_STATE_TRANSITION")
            self.assertEqual(body["current_status"], res["status"])
            self.assertTrue(body["current_status_label"])

        # 顧客回覆守門：PENDING 不可接受替代
        accept_pending = self.customer.post(
            f"/api/reservations/{res1001['booking_code']}/respond",
            json={"action": "accept", "token": res1001["query_token"]},
        )
        self.assertEqual(accept_pending.status_code, 409)
        self.assertEqual(accept_pending.get_json()["current_status"], "PENDING")

        # 已確認可由顧客自行取消
        cust_cancel = self.customer.post(
            f"/api/reservations/{res1003['booking_code']}/respond",
            json={"action": "cancel", "token": res1003["query_token"]},
        )
        self.assertEqual(cust_cancel.status_code, 200)
        cancelled = cust_cancel.get_json()["reservation"]
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertEqual(cancelled["cancelled_by"], "customer")
        self.assertEqual(cancelled["cancel_reason"], "顧客取消已確認訂位")

        # Token 驗證
        no_token = self.customer.get(f"/api/reservations/{res1001['booking_code']}")
        self.assertEqual(no_token.status_code, 403)
        wrong_token = self.customer.get(
            f"/api/reservations/{res1001['booking_code']}", query_string={"token": "abc"}
        )
        self.assertEqual(wrong_token.status_code, 403)
        good_token = self.customer.get(
            f"/api/reservations/{res1001['booking_code']}", query_string={"token": res1001["query_token"]}
        )
        self.assertEqual(good_token.status_code, 200)
        missing = self.customer.get("/api/reservations/by-token/does-not-exist")
        self.assertEqual(missing.status_code, 404)

        # 登出後 API 立即失效
        logout = self.staff.get("/staff/logout")
        self.assertEqual(logout.status_code, 302)
        after_logout = self.staff.get("/api/staff/reservations")
        self.assertEqual(after_logout.status_code, 401)

    # ------------------------------------------------------------------
    # 表單與 API 輸入驗證
    # ------------------------------------------------------------------
    def test_08_validation(self):
        base = self.valid_payload()

        def post(payload, expected_field=None):
            resp = self.customer.post("/api/reservations", json=payload)
            self.assertEqual(resp.status_code, 400, resp.get_data(as_text=True))
            if expected_field:
                self.assertEqual(resp.get_json().get("field"), expected_field, resp.get_json())
            return resp

        post({**base, "customer_name": "   "}, "customer_name")
        post({**base, "customer_name": "名" * 41}, "customer_name")
        post({**base, "phone": "12345"}, "phone")
        post({**base, "phone": "abc"}, "phone")

        post({**base, "dining_date": "2020-01-01"}, "dining_date")
        post({**base, "dining_date": "2026/12/20"}, "dining_date")
        post({**base, "dining_date": "2026-02-30"}, "dining_date")
        post({**base, "dining_date": ""}, "dining_date")

        post({**base, "time_slot": "21:00"}, "time_slot")
        post({**base, "time_slot": "18:15"}, "time_slot")
        post({**base, "time_slot": ""}, "time_slot")

        for bad_party in (0, 21, -1, 2.5, "abc", True, None):
            post({**base, "party_size": bad_party}, "party_size")

        wc_base = {**base, "has_wheelchair": True, "party_size": 2, "wheelchair_count": 1}
        post({**wc_base, "wheelchair_count": 0}, "wheelchair_count")
        post({**wc_base, "wheelchair_count": 3}, "wheelchair_count")
        post({**wc_base, "wheelchair_count": "two"}, "wheelchair_count")
        post({**base, "has_wheelchair": True, "wheelchair_count": 1, "party_size": 1, "accessibility_notes": "x" * 301}, "accessibility_notes")
        post({**base, "accessibility_notes": "x" * 301}, "accessibility_notes")
        post({**base, "accessibility_tags": [f"t{i}" for i in range(9)]}, "accessibility_tags")
        post({**base, "accessibility_tags": ["x" * 31]}, "accessibility_tags")
        post({**base, "accessibility_tags": 123}, "accessibility_tags")

        # 非 JSON / 非物件
        bad_json = self.customer.post("/api/reservations", data="{not json", content_type="application/json")
        self.assertEqual(bad_json.status_code, 400)
        list_json = self.customer.post("/api/reservations", json=[1, 2, 3])
        self.assertEqual(list_json.status_code, 400)

        # 今日已過時段（若執行時間早於最早時段，則無過去時段可測）
        now_hm = datetime.now().strftime("%H:%M")
        past_slots = [s for s in TIME_SLOTS if s <= now_hm]
        if past_slots:
            post({**base, "dining_date": today_iso(), "time_slot": past_slots[0]}, "time_slot")

        # 布林字串 "false" 不可被誤判為 True
        resp = self.customer.post(
            "/api/reservations",
            json={**base, "has_wheelchair": "false", "wheelchair_count": 2, "need_seat_removal": True},
        )
        self.assertEqual(resp.status_code, 201)
        created = resp.get_json()["reservation"]
        self.assertFalse(created["has_wheelchair"])
        self.assertEqual(created["wheelchair_count"], 0)
        self.assertFalse(created["need_seat_removal"])

        # 輪椅訂位未填數量時預設 1 台；need_seat_removal 可獨立勾選
        resp2 = self.customer.post(
            "/api/reservations",
            json={
                **base,
                "phone": "0911-222-333",
                "has_wheelchair": True,
                "party_size": 4,
                "need_seat_removal": True,
            },
        )
        self.assertEqual(resp2.status_code, 201, resp2.get_data(as_text=True))
        wc_res = resp2.get_json()["reservation"]
        self.assertTrue(wc_res["has_wheelchair"])
        self.assertEqual(wc_res["wheelchair_count"], 1)
        self.assertTrue(wc_res["need_seat_removal"])

    # ------------------------------------------------------------------
    # 餐廳資訊設定同步 + Demo 重置
    # ------------------------------------------------------------------
    def test_09_settings_sync_and_demo_reset(self):
        info = self.customer.get("/api/restaurant-info")
        self.assertEqual(info.status_code, 200)
        info_json = info.get_json()
        self.assertEqual([f["key"] for f in info_json["facilities"]], ["ramp", "table", "restroom"])
        self.assertEqual(len(info_json["time_slots"]), len(TIME_SLOTS))
        self.assertEqual(len(info_json["seats"]), len(AVAILABLE_SEATS))

        # 未登入不可改設定
        deny = self.customer.put("/api/staff/settings", json={f: "x" for f in SETTINGS_FIELDS})
        self.assertEqual(deny.status_code, 401)

        self.login_staff()
        current = self.staff.get("/api/staff/settings").get_json()["settings"]
        for field in SETTINGS_FIELDS:
            self.assertTrue(current[field])

        payload = {field: current[field] for field in SETTINGS_FIELDS}
        payload.update(
            {
                "restaurant_name": "森食光・測試分店",
                "ramp_title": "測試斜坡：正門右側平緩坡道",
                "ramp_detail": "測試用斜坡說明，輪椅可平順入店。",
                "table_title": "測試友善桌：桌下淨高 75cm",
                "restroom_title": "測試無障礙廁所：一樓入口右轉",
            }
        )
        put = self.staff.put("/api/staff/settings", json=payload)
        self.assertEqual(put.status_code, 200, put.get_data(as_text=True))
        saved = put.get_json()["settings"]
        self.assertEqual(saved["restaurant_name"], "森食光・測試分店")
        self.assertEqual(saved["ramp_title"], payload["ramp_title"])

        # 公開 API 與前台 SSR 同步
        public_info = self.customer.get("/api/restaurant-info").get_json()
        self.assertEqual(public_info["name"], "森食光・測試分店")
        ramp = next(f for f in public_info["facilities"] if f["key"] == "ramp")
        self.assertEqual(ramp["title"], payload["ramp_title"])
        self.assertEqual(ramp["detail"], payload["ramp_detail"])
        home_html = self.customer.get("/").get_data(as_text=True)
        self.assertIn(payload["ramp_title"], home_html)
        self.assertIn(payload["table_title"], home_html)
        self.assertIn("森食光・測試分店", home_html)

        # 驗證：缺欄位 / 空值 / 格式錯誤
        missing = {k: v for k, v in payload.items() if k != "ramp_detail"}
        bad_put = self.staff.put("/api/staff/settings", json=missing)
        self.assertEqual(bad_put.status_code, 400)
        self.assertEqual(bad_put.get_json()["field"], "ramp_detail")
        too_long = {**payload, "restaurant_name": "長" * 61}
        bad_put2 = self.staff.put("/api/staff/settings", json=too_long)
        self.assertEqual(bad_put2.status_code, 400)
        self.assertEqual(bad_put2.get_json()["field"], "restaurant_name")

        # 建立一筆新訂位後重置 Demo，應回到 6 筆且保留餐廳設定
        extra = self.create_reservation(phone="0999-888-777")
        code = extra["booking_code"]
        reset = self.staff.post("/api/staff/demo/reset")
        self.assertEqual(reset.status_code, 200)
        self.assertTrue(reset.get_json()["ok"])
        after_reset = self.staff_list()
        codes = [r["booking_code"] for r in after_reset["reservations"]]
        self.assertEqual(len(codes), 6)
        self.assertEqual(sorted(codes), [f"RES-100{i}" for i in range(1, 7)])
        self.assertNotIn(code, codes)
        # 重置後 Token 已更新，舊連結失效
        gone = self.customer.get(f"/api/reservations/by-token/{extra['query_token']}")
        self.assertEqual(gone.status_code, 404)
        # 餐廳設定保留
        kept = self.customer.get("/api/restaurant-info").get_json()
        self.assertEqual(kept["name"], "森食光・測試分店")
        # 重置後新 Token 可用
        new1001 = self.find_by_code("RES-1001")
        self.assertNotEqual(new1001["query_token"], extra["query_token"])
        fresh = self.customer.get(f"/api/reservations/by-token/{new1001['query_token']}")
        self.assertEqual(fresh.status_code, 200)

    # ------------------------------------------------------------------
    # 頁面可存取性基線（skip link / 語意 / 主要控制項）
    # ------------------------------------------------------------------
    def test_10_pages_render(self):
        for path, marker in [
            ("/", "skip-link"),
            ("/staff/login", "login-card"),
        ]:
            resp = self.customer.get(path)
            self.assertEqual(resp.status_code, 200, path)
            html = resp.get_data(as_text=True)
            self.assertIn(marker, html)
            self.assertIn('lang="zh-Hant"', html)
        self.login_staff()
        dash = self.staff.get("/staff")
        self.assertEqual(dash.status_code, 200)
        html = dash.get_data(as_text=True)
        for marker in ["skip-link", "statusFilterTabs", "wheelchairOnlyToggle", "settingsModal", "notificationsModal"]:
            self.assertIn(marker, html)
        self.assertIn('for="dateFilter"', html)
        self.assertIn("aria-live", html)

        # 不存在的 API / 路徑回 JSON 或 404
        nf = self.customer.get("/api/does-not-exist")
        self.assertEqual(nf.status_code, 404)
        self.assertEqual(nf.get_json()["code"], "NOT_FOUND")
        wrong_method = self.customer.get("/api/reservations")
        self.assertEqual(wrong_method.status_code, 405)


class LegacyMigrationTests(unittest.TestCase):
    """舊版資料庫（小寫狀態、17 欄位）安全遷移。"""

    OLD_SCHEMA = """
    CREATE TABLE reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        booking_code TEXT UNIQUE NOT NULL,
        customer_name TEXT NOT NULL,
        phone TEXT NOT NULL,
        dining_date TEXT NOT NULL,
        time_slot TEXT NOT NULL,
        party_size INTEGER NOT NULL,
        has_wheelchair INTEGER DEFAULT 0,
        wheelchair_count INTEGER DEFAULT 0,
        accessibility_tags TEXT DEFAULT '',
        accessibility_notes TEXT DEFAULT '',
        status TEXT DEFAULT 'pending',
        assigned_seat TEXT DEFAULT '',
        suggested_time TEXT DEFAULT '',
        staff_note TEXT DEFAULT '',
        created_at TEXT,
        updated_at TEXT
    )
    """

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="mori_legacy_")
        self.db_path = os.path.join(self.tmpdir, "legacy.db")
        conn = sqlite3.connect(self.db_path)
        conn.execute(self.OLD_SCHEMA)
        self.tomorrow = tomorrow_iso(1)
        legacy_rows = [
            ("RES-2001", "舊客甲", "0912-000-001", self.tomorrow, "18:30", 4, 1, 1,
             "需要桌下淨高空間", "舊備註甲", "pending", "", "", "", "2026-01-01 10:00:00", "2026-01-01 10:00:00"),
            ("RES-2002", "舊客乙", "0912-000-002", self.tomorrow, "19:00", 3, 1, 1,
             "", "舊備註乙", "suggested", "A1 一樓輪椅友善四人桌", "18:00",
             "建議提早", "2026-01-02 10:00:00", "2026-01-02 11:00:00"),
            ("RES-2003", "舊客丙", "0912-000-003", self.tomorrow, "12:00", 2, 0, 0,
             "", "", "confirmed", "B1 一樓一般窗邊四人座", "",
             "已確認", "2026-01-03 09:00:00", "2026-01-03 09:30:00"),
            ("RES-2004", "舊客丁", "0912-000-004", self.tomorrow, "13:00", 5, 1, 1,
             "", "額滿", "rejected", "", "",
             "額滿婉拒", "2026-01-04 09:00:00", "2026-01-04 12:00:00"),
            ("RES-2005", "舊客戊", "0912-000-005", self.tomorrow, "17:30", 2, 0, 0,
             "", "", "cancelled", "", "",
             "", "2026-01-05 09:00:00", "2026-01-05 10:00:00"),
        ]
        conn.executemany(
            """
            INSERT INTO reservations (
                booking_code, customer_name, phone, dining_date, time_slot, party_size,
                has_wheelchair, wheelchair_count, accessibility_tags, accessibility_notes,
                status, assigned_seat, suggested_time, staff_note, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            legacy_rows,
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_legacy_db_migrates_safely_and_idempotently(self):
        init_db(self.db_path, seed=True)  # 已有資料，不應寫入 Demo seed

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(reservations)")}
        for new_col in [
            "query_token", "phone_normalized", "need_seat_removal", "suggested_date",
            "cancel_reason", "cancelled_by", "accepted_at", "confirmed_at", "cancelled_at",
        ]:
            self.assertIn(new_col, cols)
        rows = {r["booking_code"]: r for r in conn.execute("SELECT * FROM reservations")}
        self.assertEqual(len(rows), 5, "舊資料不可遺失，且不可被 Demo seed 覆蓋")

        # 狀態映射
        self.assertEqual(rows["RES-2001"]["status"], "PENDING")
        self.assertEqual(rows["RES-2002"]["status"], "ALTERNATIVE_OFFERED")
        self.assertEqual(rows["RES-2003"]["status"], "CONFIRMED")
        self.assertEqual(rows["RES-2004"]["status"], "UNAVAILABLE")
        self.assertEqual(rows["RES-2005"]["status"], "CANCELLED")

        # 原欄位保留
        self.assertEqual(rows["RES-2001"]["customer_name"], "舊客甲")
        self.assertEqual(rows["RES-2001"]["accessibility_notes"], "舊備註甲")
        self.assertEqual(rows["RES-2001"]["accessibility_tags"], "需要桌下淨高空間")
        self.assertEqual(rows["RES-2002"]["assigned_seat"], "A1 一樓輪椅友善四人桌")
        self.assertEqual(rows["RES-2002"]["suggested_time"], "18:00")
        self.assertEqual(rows["RES-2003"]["staff_note"], "已確認")

        # 補齊新欄位
        self.assertEqual(rows["RES-2002"]["suggested_date"], self.tomorrow)
        self.assertTrue(rows["RES-2001"]["phone_normalized"], normalize_phone("0912-000-001"))
        self.assertEqual(rows["RES-2001"]["phone_normalized"], "0912000001")
        self.assertEqual(rows["RES-2003"]["confirmed_at"], "2026-01-03 09:30:00")
        self.assertEqual(rows["RES-2005"]["cancelled_at"], "2026-01-05 10:00:00")
        self.assertEqual(rows["RES-2005"]["cancel_reason"], "已取消")
        self.assertEqual(rows["RES-2001"]["need_seat_removal"], 0)

        tokens = [r["query_token"] for r in rows.values()]
        self.assertTrue(all(tokens))
        self.assertEqual(len(set(tokens)), 5)
        saved_tokens = tokens[:]

        # 設定表已建立
        settings = get_settings(conn)
        self.assertTrue(settings["restaurant_name"])
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("restaurant_settings", tables)
        self.assertIn("notifications", tables)
        conn.close()

        # 重複初始化：冪等、Token 與資料不變
        init_db(self.db_path, seed=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        rows2 = list(conn.execute("SELECT * FROM reservations ORDER BY booking_code"))
        conn.close()
        self.assertEqual([r["query_token"] for r in rows2], saved_tokens)
        self.assertEqual(len(rows2), 5)

        # 透過新版 App 操作舊資料：逾期替代時段仍可取消，狀態機正常
        app = create_app(db_path=self.db_path, seed_demo=False)
        app.config.update(TESTING=True)
        client = app.test_client()
        lookup = client.get("/api/reservations/lookup", query_string={"q": "0912000002"})
        self.assertEqual(lookup.status_code, 200)
        migrated = lookup.get_json()["reservations"][0]
        self.assertEqual(migrated["booking_code"], "RES-2002")
        self.assertEqual(migrated["status"], "ALTERNATIVE_OFFERED")
        self.assertEqual(migrated["status_url"], f"/r/{migrated['query_token']}")

        staff = app.test_client()
        staff.post("/staff/login", data={"username": STAFF_USER, "password": STAFF_PASS})
        # 舊 confirmed 資料不可再確認
        rows_by_code = {r["booking_code"]: r for r in staff.get("/api/staff/reservations").get_json()["reservations"]}
        again = staff.post(f"/api/staff/reservations/{rows_by_code['RES-2003']['id']}/confirm", json={})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.get_json()["current_status"], "CONFIRMED")

        reply = client.post(
            "/api/reservations/RES-2002/respond",
            json={"action": "cancel", "token": migrated["query_token"]},
        )
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.get_json()["reservation"]["status"], "CANCELLED")
        notifs = staff.get(f"/api/staff/reservations/{migrated['id']}/notifications").get_json()["notifications"]
        self.assertIn("cancelled_by_customer", [n["event"] for n in notifs])


class NotificationModuleTests(unittest.TestCase):
    def test_channels_and_dispatch_mock(self):
        self.assertEqual(set(CHANNELS.keys()), {"sms", "email", "line"})
        for name, channel in CHANNELS.items():
            result = channel.send("0912-345-678", "測試訊息")
            self.assertTrue(result["ok"])
            self.assertTrue(result["provider"].startswith("mock"))

        tmpdir = tempfile.mkdtemp(prefix="mori_notif_")
        try:
            db_path = os.path.join(tmpdir, "n.db")
            init_db(db_path, seed=False)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cur = conn.execute(
                """
                INSERT INTO reservations (
                    booking_code, query_token, customer_name, phone, phone_normalized,
                    dining_date, time_slot, party_size, has_wheelchair, wheelchair_count,
                    need_seat_removal, accessibility_tags, accessibility_notes, status,
                    assigned_seat, suggested_date, suggested_time, staff_note,
                    cancel_reason, cancelled_by, accepted_at, confirmed_at, cancelled_at,
                    created_at, updated_at
                ) VALUES ('RES-3001','tok','測試','0912345678','0912345678',?, '18:30', 2, 0, 0,
                          0, '', '', 'PENDING', '', '', '', '', '', '', '', '', '', ?, ?)
                """,
                (tomorrow_iso(1), ts, ts),
            )
            row = conn.execute("SELECT * FROM reservations WHERE id = ?", (cur.lastrowid,)).fetchone()
            settings = get_settings(conn)
            results = dispatch_notification(
                conn, row, "created", settings, "http://127.0.0.1:5000/r/tok",
                channels=("sms", "email", "line", "unknown"),
            )
            self.assertEqual(len(results), 3)
            logged = conn.execute("SELECT * FROM notifications ORDER BY id").fetchall()
            self.assertEqual([r["channel"] for r in logged], ["sms", "email", "line"])
            self.assertTrue(all(r["status"] == "mocked" for r in logged))
            self.assertTrue(all("RES-3001" in r["message"] for r in logged))
            conn.close()
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
