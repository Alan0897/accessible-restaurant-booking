"""SQLite 資料層：Schema、安全遷移、預設設定與 Demo 種子資料。

設計原則
- 單檔 SQLite，免安裝資料庫伺服器。
- init_db() 可重複執行：自動補齊舊資料表缺少的欄位，不刪除既有資料。
- 所有 SQL 皆使用參數化查詢。
"""
from __future__ import annotations

import os
import random
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB_PATH = os.environ.get("RESTAURANT_DB_PATH") or os.path.join(BASE_DIR, "restaurant.db")

# ---------------------------------------------------------------------------
# 狀態機常數
# ---------------------------------------------------------------------------
STATUS_PENDING = "PENDING"
STATUS_ALTERNATIVE_OFFERED = "ALTERNATIVE_OFFERED"
STATUS_CONFIRMED = "CONFIRMED"
STATUS_UNAVAILABLE = "UNAVAILABLE"
STATUS_CANCELLED = "CANCELLED"

VALID_STATUSES = (
    STATUS_PENDING,
    STATUS_ALTERNATIVE_OFFERED,
    STATUS_CONFIRMED,
    STATUS_UNAVAILABLE,
    STATUS_CANCELLED,
)
TERMINAL_STATUSES = (STATUS_UNAVAILABLE, STATUS_CANCELLED)

STATUS_LABELS = {
    STATUS_PENDING: "待確認",
    STATUS_ALTERNATIVE_OFFERED: "等待顧客回覆替代時段",
    STATUS_CONFIRMED: "已確認",
    STATUS_UNAVAILABLE: "無法安排",
    STATUS_CANCELLED: "已取消",
}
STATUS_SHORT_LABELS = {
    STATUS_PENDING: "待確認",
    STATUS_ALTERNATIVE_OFFERED: "等待顧客回覆",
    STATUS_CONFIRMED: "已確認",
    STATUS_UNAVAILABLE: "無法安排",
    STATUS_CANCELLED: "已取消",
}

# 舊版小寫狀態 → 新版標準狀態
LEGACY_STATUS_MAP = {
    "pending": STATUS_PENDING,
    "suggested": STATUS_ALTERNATIVE_OFFERED,
    "confirmed": STATUS_CONFIRMED,
    "rejected": STATUS_UNAVAILABLE,
    "cancelled": STATUS_CANCELLED,
    "canceled": STATUS_CANCELLED,
}

# ---------------------------------------------------------------------------
# 餐廳營運設定（與原本 app.py 一致）
# ---------------------------------------------------------------------------
TIME_SLOTS = [
    "11:30", "12:00", "12:30", "13:00",
    "17:30", "18:00", "18:30", "19:00", "19:30", "20:00",
]

AVAILABLE_SEATS = [
    {"id": "A1", "label": "A1 一樓輪椅友善四人桌", "wheelchair_friendly": True},
    {"id": "A2", "label": "A2 一樓輪椅友善雙人併桌", "wheelchair_friendly": True},
    {"id": "A3", "label": "A3 一樓入口寬敞四人桌", "wheelchair_friendly": True},
    {"id": "B1", "label": "B1 一樓一般窗邊四人座", "wheelchair_friendly": False},
    {"id": "B2", "label": "B2 二樓靜謐雙人／四人座", "wheelchair_friendly": False},
]
WHEELCHAIR_FRIENDLY_SEAT_LABELS = {s["label"] for s in AVAILABLE_SEATS if s["wheelchair_friendly"]}
SEAT_LABELS = [s["label"] for s in AVAILABLE_SEATS]

DEFAULT_WHEELCHAIR_SEAT = "A1 一樓輪椅友善四人桌"
DEFAULT_REGULAR_SEAT = "B1 一樓一般窗邊四人座"

DEFAULT_SETTINGS = {
    "restaurant_name": "森食光・無障礙友善餐廳",
    "address": "台北市大安區仁愛路四段 112 巷 18 號 1 樓",
    "phone": "(02) 2700-8899",
    "ramp_title": "正門無台階平緩斜坡",
    "ramp_detail": "正門左側設有 1:12 固定式防滑斜坡，自動感應門淨寬 110cm，輪椅可順暢直入。",
    "table_title": "一樓輪椅友善桌下淨高 72cm",
    "table_detail": "A1–A3 友善桌桌下淨高 72cm、桌腳內縮設計，可容納標準與電動輪椅直接靠桌。",
    "restroom_title": "一樓寬敞無障礙廁所",
    "restroom_detail": "位於一樓座位區左後方約 5 公尺平面直達，備 L 型安全扶手、緊急呼叫鈴與 150cm 迴轉空間。",
}
SETTINGS_FIELDS = tuple(DEFAULT_SETTINGS.keys())

# ---------------------------------------------------------------------------
# 基本工具
# ---------------------------------------------------------------------------


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_phone(phone) -> str:
    return re.sub(r"[\s\-()]+", "", str(phone or "").strip())


def generate_booking_code(conn: sqlite3.Connection) -> str:
    for _ in range(50):
        code = f"RES-{random.randint(1000, 9999)}"
        exists = conn.execute(
            "SELECT 1 FROM reservations WHERE booking_code = ?", (code,)
        ).fetchone()
        if not exists:
            return code
    return f"RES-{secrets.randbelow(90000) + 10000}"


def generate_query_token(conn: sqlite3.Connection) -> str:
    for _ in range(50):
        token = secrets.token_urlsafe(18)
        exists = conn.execute(
            "SELECT 1 FROM reservations WHERE query_token = ?", (token,)
        ).fetchone()
        if not exists:
            return token
    return secrets.token_urlsafe(32)


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DEFAULT_DB_PATH
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 8000")
    return conn


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------
CREATE_RESERVATIONS_SQL = """
CREATE TABLE IF NOT EXISTS reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_code TEXT NOT NULL UNIQUE,
    query_token TEXT NOT NULL DEFAULT '',
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    phone_normalized TEXT NOT NULL DEFAULT '',
    dining_date TEXT NOT NULL,
    time_slot TEXT NOT NULL,
    party_size INTEGER NOT NULL,
    has_wheelchair INTEGER NOT NULL DEFAULT 0,
    wheelchair_count INTEGER NOT NULL DEFAULT 0,
    need_seat_removal INTEGER NOT NULL DEFAULT 0,
    accessibility_tags TEXT NOT NULL DEFAULT '',
    accessibility_notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    assigned_seat TEXT NOT NULL DEFAULT '',
    suggested_date TEXT NOT NULL DEFAULT '',
    suggested_time TEXT NOT NULL DEFAULT '',
    staff_note TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT '',
    cancelled_by TEXT NOT NULL DEFAULT '',
    accepted_at TEXT NOT NULL DEFAULT '',
    confirmed_at TEXT NOT NULL DEFAULT '',
    cancelled_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

CREATE_SETTINGS_SQL = """
CREATE TABLE IF NOT EXISTS restaurant_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    restaurant_name TEXT NOT NULL,
    address TEXT NOT NULL,
    phone TEXT NOT NULL,
    ramp_title TEXT NOT NULL,
    ramp_detail TEXT NOT NULL,
    table_title TEXT NOT NULL,
    table_detail TEXT NOT NULL,
    restroom_title TEXT NOT NULL,
    restroom_detail TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

CREATE_NOTIFICATIONS_SQL = """
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER NOT NULL REFERENCES reservations(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    event TEXT NOT NULL,
    recipient TEXT NOT NULL,
    message TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'mock',
    status TEXT NOT NULL DEFAULT 'mocked',
    created_at TEXT NOT NULL
)
"""

# 舊資料表可能缺少的欄位： (欄位名稱, ALTER TABLE 定義)
RESERVATION_COLUMN_MIGRATIONS = [
    ("query_token", "TEXT NOT NULL DEFAULT ''"),
    ("phone_normalized", "TEXT NOT NULL DEFAULT ''"),
    ("need_seat_removal", "INTEGER NOT NULL DEFAULT 0"),
    ("suggested_date", "TEXT NOT NULL DEFAULT ''"),
    ("cancel_reason", "TEXT NOT NULL DEFAULT ''"),
    ("cancelled_by", "TEXT NOT NULL DEFAULT ''"),
    ("accepted_at", "TEXT NOT NULL DEFAULT ''"),
    ("confirmed_at", "TEXT NOT NULL DEFAULT ''"),
    ("cancelled_at", "TEXT NOT NULL DEFAULT ''"),
]


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_reservation_columns(conn: sqlite3.Connection) -> None:
    existing = _table_columns(conn, "reservations")
    for col, ddl in RESERVATION_COLUMN_MIGRATIONS:
        if col not in existing:
            # 欄位名稱與 DDL 皆為程式內常數，非使用者輸入
            conn.execute(f"ALTER TABLE reservations ADD COLUMN {col} {ddl}")


def _migrate_reservations(conn: sqlite3.Connection) -> None:
    """將舊資料安全轉換為新版狀態碼，並補齊 Token / 正規化手機 / 時間戳記。"""
    # 1) 舊版狀態碼轉換
    for old, new in LEGACY_STATUS_MAP.items():
        conn.execute("UPDATE reservations SET status = ? WHERE status = ?", (new, old))

    # 2) 逐筆補齊新欄位
    rows = conn.execute("SELECT * FROM reservations ORDER BY id ASC").fetchall()
    used_tokens: set[str] = {r["query_token"] for r in rows if r["query_token"]}
    for row in rows:
        updates: dict[str, object] = {}

        token = (row["query_token"] or "").strip()
        if not token or token in used_tokens - {token} or _duplicate_token_count(conn, token) > 1:
            token = _unique_token(conn, used_tokens)
            updates["query_token"] = token
        used_tokens.add(token)

        norm_phone = normalize_phone(row["phone"])
        if (row["phone_normalized"] or "") != norm_phone:
            updates["phone_normalized"] = norm_phone

        if row["status"] == STATUS_ALTERNATIVE_OFFERED and not (row["suggested_date"] or ""):
            updates["suggested_date"] = row["dining_date"]

        if row["status"] == STATUS_CONFIRMED and not (row["confirmed_at"] or ""):
            updates["confirmed_at"] = row["updated_at"] or row["created_at"] or now_str()

        if row["status"] == STATUS_CANCELLED:
            if not (row["cancelled_at"] or ""):
                updates["cancelled_at"] = row["updated_at"] or now_str()
            if not (row["cancel_reason"] or ""):
                updates["cancel_reason"] = "已取消"

        if updates:
            set_clause = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE reservations SET {set_clause} WHERE id = ?",
                (*updates.values(), row["id"]),
            )


def _duplicate_token_count(conn: sqlite3.Connection, token: str) -> int:
    if not token:
        return 0
    return conn.execute(
        "SELECT COUNT(*) FROM reservations WHERE query_token = ?", (token,)
    ).fetchone()[0]


def _unique_token(conn: sqlite3.Connection, used_tokens: set[str]) -> str:
    for _ in range(100):
        token = secrets.token_urlsafe(18)
        if token in used_tokens:
            continue
        if conn.execute("SELECT 1 FROM reservations WHERE query_token = ?", (token,)).fetchone():
            continue
        return token
    return secrets.token_urlsafe(32)


def _create_indexes(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reservations_status ON reservations(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reservations_date ON reservations(dining_date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reservations_phone ON reservations(phone_normalized)")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_reservations_query_token ON reservations(query_token)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_notifications_reservation ON notifications(reservation_id)"
    )


# ---------------------------------------------------------------------------
# 餐廳無障礙資訊設定
# ---------------------------------------------------------------------------


def seed_default_settings(conn: sqlite3.Connection) -> None:
    exists = conn.execute("SELECT 1 FROM restaurant_settings WHERE id = 1").fetchone()
    if exists:
        return
    ts = now_str()
    conn.execute(
        """
        INSERT INTO restaurant_settings (
            id, restaurant_name, address, phone,
            ramp_title, ramp_detail, table_title, table_detail,
            restroom_title, restroom_detail, updated_at
        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            DEFAULT_SETTINGS["restaurant_name"],
            DEFAULT_SETTINGS["address"],
            DEFAULT_SETTINGS["phone"],
            DEFAULT_SETTINGS["ramp_title"],
            DEFAULT_SETTINGS["ramp_detail"],
            DEFAULT_SETTINGS["table_title"],
            DEFAULT_SETTINGS["table_detail"],
            DEFAULT_SETTINGS["restroom_title"],
            DEFAULT_SETTINGS["restroom_detail"],
            ts,
        ),
    )


def get_settings(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT * FROM restaurant_settings WHERE id = 1").fetchone()
    if not row:
        seed_default_settings(conn)
        row = conn.execute("SELECT * FROM restaurant_settings WHERE id = 1").fetchone()
    settings = dict(DEFAULT_SETTINGS)
    for key in SETTINGS_FIELDS:
        settings[key] = row[key]
    settings["updated_at"] = row["updated_at"]
    return settings


def update_settings(conn: sqlite3.Connection, updates: dict) -> dict:
    values = {key: str(updates[key]).strip() for key in SETTINGS_FIELDS if key in updates}
    if values:
        set_clause = ", ".join(f"{col} = ?" for col in values)
        conn.execute(
            f"UPDATE restaurant_settings SET {set_clause}, updated_at = ? WHERE id = 1",
            (*values.values(), now_str()),
        )
        conn.commit()
    return get_settings(conn)


def restaurant_info_payload(settings: dict) -> dict:
    """組裝前台設施預覽卡與動線指引共用資料。"""
    return {
        "name": settings["restaurant_name"],
        "address": settings["address"],
        "phone": settings["phone"],
        "updated_at": settings.get("updated_at", ""),
        "facilities": [
            {
                "key": "ramp",
                "title": settings["ramp_title"],
                "detail": settings["ramp_detail"],
            },
            {
                "key": "table",
                "title": settings["table_title"],
                "detail": settings["table_detail"],
            },
            {
                "key": "restroom",
                "title": settings["restroom_title"],
                "detail": settings["restroom_detail"],
            },
        ],
        "time_slots": TIME_SLOTS,
        "seats": AVAILABLE_SEATS,
        "today": date.today().strftime("%Y-%m-%d"),
    }


# ---------------------------------------------------------------------------
# Demo 種子資料
# ---------------------------------------------------------------------------
def _seed_notification(conn: sqlite3.Connection, reservation_id: int, event: str,
                       recipient: str, message: str, ts: str) -> None:
    conn.execute(
        """
        INSERT INTO notifications (
            reservation_id, channel, event, recipient, message, provider, status, created_at
        ) VALUES (?, 'sms', ?, ?, ?, 'mock', 'mocked', ?)
        """,
        (reservation_id, event, recipient, message, ts),
    )


def seed_demo_data(conn: sqlite3.Connection, force: bool = False, base_url: str = "http://127.0.0.1:5000") -> None:
    """寫入示範資料；force=True 時清空訂位與通知後重建（保留餐廳設定）。"""
    if force:
        conn.execute("DELETE FROM notifications")
        conn.execute("DELETE FROM reservations")
        try:
            conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('reservations', 'notifications')")
        except sqlite3.OperationalError:
            pass
    else:
        count = conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]
        if count > 0:
            return

    today = date.today()
    today_str = today.strftime("%Y-%m-%d")
    tomorrow = (today + timedelta(days=1)).strftime("%Y-%m-%d")
    day_after = (today + timedelta(days=2)).strftime("%Y-%m-%d")
    ts = now_str()
    link = lambda token: f"{base_url.rstrip('/')}/r/{token}"  # noqa: E731

    seeds = [
        {
            "booking_code": "RES-1001", "customer_name": "陳雅婷", "phone": "0912-345-678",
            "dining_date": tomorrow, "time_slot": "18:30", "party_size": 4,
            "has_wheelchair": 1, "wheelchair_count": 1, "need_seat_removal": 1,
            "accessibility_tags": "需要桌下淨高空間,需要鄰近無障礙廁所",
            "accessibility_notes": "同行長輩使用電動輪椅，希望能安排一樓不需上下階梯的座位。",
            "status": STATUS_PENDING, "assigned_seat": "", "suggested_date": "", "suggested_time": "",
            "staff_note": "", "cancel_reason": "", "cancelled_by": "",
            "accepted_at": "", "confirmed_at": "", "cancelled_at": "",
        },
        {
            "booking_code": "RES-1002", "customer_name": "林志明", "phone": "0922-888-999",
            "dining_date": tomorrow, "time_slot": "19:00", "party_size": 3,
            "has_wheelchair": 1, "wheelchair_count": 1, "need_seat_removal": 0,
            "accessibility_tags": "需要入口斜坡引導,需要桌下淨高空間",
            "accessibility_notes": "推手動輪椅一位，希望靠走道方便進出。",
            "status": STATUS_ALTERNATIVE_OFFERED, "assigned_seat": "A1 一樓輪椅友善四人桌",
            "suggested_date": tomorrow, "suggested_time": "18:00",
            "staff_note": "19:00 一樓輪椅友善區已滿，為您優先保留 18:00 的 A1 一樓輪椅友善四人桌（桌下淨高 72cm，鄰近入口斜坡與一樓無障礙廁所），請問是否方便提前半小時入席？",
            "cancel_reason": "", "cancelled_by": "",
            "accepted_at": "", "confirmed_at": "", "cancelled_at": "",
        },
        {
            "booking_code": "RES-1003", "customer_name": "王美華", "phone": "0933-111-222",
            "dining_date": tomorrow, "time_slot": "12:00", "party_size": 4,
            "has_wheelchair": 1, "wheelchair_count": 1, "need_seat_removal": 0,
            "accessibility_tags": "需要桌下淨高空間,需要鄰近無障礙廁所",
            "accessibility_notes": "攜帶一台折疊輪椅與助行器，感謝協助安排。",
            "status": STATUS_CONFIRMED, "assigned_seat": "A1 一樓輪椅友善四人桌",
            "suggested_date": "", "suggested_time": "",
            "staff_note": "已為您預留正門入口左側斜坡直達的 A1 桌位，桌邊已預留輪椅迴轉與停靠空間。",
            "cancel_reason": "", "cancelled_by": "",
            "accepted_at": "", "confirmed_at": ts, "cancelled_at": "",
        },
        {
            "booking_code": "RES-1004", "customer_name": "張家豪", "phone": "0955-666-777",
            "dining_date": tomorrow, "time_slot": "18:30", "party_size": 2,
            "has_wheelchair": 0, "wheelchair_count": 0, "need_seat_removal": 0,
            "accessibility_tags": "", "accessibility_notes": "慶祝生日，如有靠窗安靜座位佳。",
            "status": STATUS_PENDING, "assigned_seat": "", "suggested_date": "", "suggested_time": "",
            "staff_note": "", "cancel_reason": "", "cancelled_by": "",
            "accepted_at": "", "confirmed_at": "", "cancelled_at": "",
        },
        {
            "booking_code": "RES-1005", "customer_name": "李淑芬", "phone": "0966-222-333",
            "dining_date": tomorrow, "time_slot": "13:00", "party_size": 5,
            "has_wheelchair": 1, "wheelchair_count": 1, "need_seat_removal": 1,
            "accessibility_tags": "需要入口斜坡引導,需要桌下淨高空間",
            "accessibility_notes": "需要較寬的桌邊空間停放電動輪椅。",
            "status": STATUS_UNAVAILABLE, "assigned_seat": "", "suggested_date": "", "suggested_time": "",
            "staff_note": "非常抱歉，該日期同時段一樓輪椅友善座位與可合併桌次皆已額滿，建議您改選其他日期或時段，我們將優先為您保留。",
            "cancel_reason": "", "cancelled_by": "",
            "accepted_at": "", "confirmed_at": "", "cancelled_at": "",
        },
        {
            "booking_code": "RES-1006", "customer_name": "黃俊傑", "phone": "0977-444-555",
            "dining_date": day_after, "time_slot": "19:00", "party_size": 2,
            "has_wheelchair": 0, "wheelchair_count": 0, "need_seat_removal": 0,
            "accessibility_tags": "", "accessibility_notes": "",
            "status": STATUS_CANCELLED, "assigned_seat": "", "suggested_date": "", "suggested_time": "",
            "staff_note": "", "cancel_reason": "顧客行程異動，主動取消", "cancelled_by": "customer",
            "accepted_at": "", "confirmed_at": "", "cancelled_at": ts,
        },
    ]

    inserted: list[tuple[int, dict, str]] = []
    for seed in seeds:
        token = generate_query_token(conn)
        cur = conn.execute(
            """
            INSERT INTO reservations (
                booking_code, query_token, customer_name, phone, phone_normalized,
                dining_date, time_slot, party_size, has_wheelchair, wheelchair_count,
                need_seat_removal, accessibility_tags, accessibility_notes, status,
                assigned_seat, suggested_date, suggested_time, staff_note,
                cancel_reason, cancelled_by, accepted_at, confirmed_at, cancelled_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                seed["booking_code"], token, seed["customer_name"], seed["phone"],
                normalize_phone(seed["phone"]), seed["dining_date"], seed["time_slot"],
                seed["party_size"], seed["has_wheelchair"], seed["wheelchair_count"],
                seed["need_seat_removal"], seed["accessibility_tags"], seed["accessibility_notes"],
                seed["status"], seed["assigned_seat"], seed["suggested_date"], seed["suggested_time"],
                seed["staff_note"], seed["cancel_reason"], seed["cancelled_by"],
                seed["accepted_at"], seed["confirmed_at"], seed["cancelled_at"], ts, ts,
            ),
        )
        inserted.append((cur.lastrowid, seed, token))

    # 為種子資料補上模擬通知紀錄，讓後台「通知紀錄」有內容可看
    settings_name = "森食光"
    for res_id, seed, token in inserted:
        customer = seed["customer_name"]
        head = f"【{settings_name}】{customer}您好，"
        url = link(token)
        base_msg = (
            f"{head}已收到訂位申請 {seed['booking_code']}：{seed['dining_date']} {seed['time_slot']}，"
            f"{seed['party_size']} 位。專屬查詢頁：{url}"
        )
        _seed_notification(conn, res_id, "created", seed["phone"], base_msg, ts)
        if seed["status"] == STATUS_ALTERNATIVE_OFFERED:
            _seed_notification(
                conn, res_id, "alternative_offered", seed["phone"],
                f"{head}原時段 {seed['dining_date']} {seed['time_slot']} 暫時無法安排，"
                f"為您保留替代時段 {seed['suggested_date']} {seed['suggested_time']}（{seed['assigned_seat']}）。"
                f"請點擊連結回覆是否接受：{url}",
                ts,
            )
        elif seed["status"] == STATUS_CONFIRMED:
            _seed_notification(
                conn, res_id, "confirmed", seed["phone"],
                f"{head}您的訂位已確認！{seed['dining_date']} {seed['time_slot']}，"
                f"{seed['party_size']} 位，座位：{seed['assigned_seat']}。入店動線指引：{url}",
                ts,
            )
        elif seed["status"] == STATUS_UNAVAILABLE:
            _seed_notification(
                conn, res_id, "unavailable", seed["phone"],
                f"{head}很抱歉，目前無法安排 {seed['dining_date']} {seed['time_slot']} 的訂位。"
                f"{seed['staff_note']} 可重新選擇其他時段：{url}",
                ts,
            )
        elif seed["status"] == STATUS_CANCELLED:
            _seed_notification(
                conn, res_id, "cancelled_by_customer", seed["phone"],
                f"{head}您的訂位 {seed['booking_code']} 已取消（{seed['cancel_reason']}）。如需重新訂位：{url}",
                ts,
            )


# ---------------------------------------------------------------------------
# 初始化與遷移入口
# ---------------------------------------------------------------------------


def init_db(db_path: str | None = None, seed: bool = True) -> None:
    """建立資料表、執行安全遷移、補齊設定，必要時寫入 Demo 資料。"""
    path = db_path or DEFAULT_DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)

    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 8000")
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass

        with conn:
            conn.execute(CREATE_RESERVATIONS_SQL)
            conn.execute(CREATE_SETTINGS_SQL)
            conn.execute(CREATE_NOTIFICATIONS_SQL)
            _ensure_reservation_columns(conn)
            _migrate_reservations(conn)
            _create_indexes(conn)
            seed_default_settings(conn)
            if seed:
                seed_demo_data(conn, force=False)
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    print(f"資料庫已初始化／遷移完成：{DEFAULT_DB_PATH}")
