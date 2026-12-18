"""森食光・無障礙餐廳訂位改善系統 — Flask 後端。

啟動：python app.py
測試帳號：staff / 1234（可用環境變數 STAFF_USERNAME / STAFF_PASSWORD 覆寫）
"""
from __future__ import annotations

import hmac
import os
import re
from datetime import date, datetime
from functools import wraps

from flask import (
    Flask,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from database import (
    AVAILABLE_SEATS,
    DEFAULT_DB_PATH,
    DEFAULT_REGULAR_SEAT,
    DEFAULT_SETTINGS,
    DEFAULT_WHEELCHAIR_SEAT,
    SEAT_LABELS,
    SETTINGS_FIELDS,
    STATUS_ALTERNATIVE_OFFERED,
    STATUS_CANCELLED,
    STATUS_CONFIRMED,
    STATUS_LABELS,
    STATUS_PENDING,
    STATUS_SHORT_LABELS,
    STATUS_UNAVAILABLE,
    TERMINAL_STATUSES,
    TIME_SLOTS,
    VALID_STATUSES,
    WHEELCHAIR_FRIENDLY_SEAT_LABELS,
    generate_booking_code,
    generate_query_token,
    get_connection,
    get_settings,
    init_db,
    normalize_phone,
    now_str,
    restaurant_info_payload,
    seed_demo_data,
    update_settings,
)
from notifications import (
    dispatch_notification,
    serialize_notification,
)

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_TAGS = 8
MAX_TAG_LEN = 30
MAX_NOTES_LEN = 300

STATUS_SORT_PRIORITY = {
    STATUS_PENDING: 0,
    STATUS_ALTERNATIVE_OFFERED: 1,
    STATUS_CONFIRMED: 2,
    STATUS_UNAVAILABLE: 3,
    STATUS_CANCELLED: 4,
}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "BAD_REQUEST", **extra):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra


# ---------------------------------------------------------------------------
# 輸入解析工具
# ---------------------------------------------------------------------------


def parse_int_strict(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


def parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "on", "yes"}
    return False


def parse_date_str(value) -> date | None:
    if not isinstance(value, str) or not DATE_RE.match(value.strip()):
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def is_past_slot(dining_date: date, time_slot: str, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    today = now.date()
    if dining_date < today:
        return True
    if dining_date == today and time_slot <= now.strftime("%H:%M"):
        return True
    return False


def serialize_reservation(row) -> dict:
    tags = [t.strip() for t in (row["accessibility_tags"] or "").split(",") if t.strip()]
    token = row["query_token"] or ""
    return {
        "id": row["id"],
        "booking_code": row["booking_code"],
        "query_token": token,
        "status": row["status"],
        "status_label": STATUS_LABELS.get(row["status"], row["status"]),
        "status_short_label": STATUS_SHORT_LABELS.get(row["status"], row["status"]),
        "customer_name": row["customer_name"],
        "phone": row["phone"],
        "dining_date": row["dining_date"],
        "time_slot": row["time_slot"],
        "party_size": row["party_size"],
        "has_wheelchair": bool(row["has_wheelchair"]),
        "wheelchair_count": row["wheelchair_count"],
        "need_seat_removal": bool(row["need_seat_removal"]),
        "accessibility_tags": tags,
        "accessibility_notes": row["accessibility_notes"] or "",
        "assigned_seat": row["assigned_seat"] or "",
        "suggested_date": row["suggested_date"] or "",
        "suggested_time": row["suggested_time"] or "",
        "staff_note": row["staff_note"] or "",
        "cancel_reason": row["cancel_reason"] or "",
        "cancelled_by": row["cancelled_by"] or "",
        "accepted_at": row["accepted_at"] or "",
        "confirmed_at": row["confirmed_at"] or "",
        "cancelled_at": row["cancelled_at"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "status_url": f"/r/{token}" if token else "",
    }


def build_app_config(db_path: str | None = None) -> dict:
    return {
        "DB_PATH": db_path or os.environ.get("RESTAURANT_DB_PATH") or DEFAULT_DB_PATH,
        "SECRET_KEY": os.environ.get("FLASK_SECRET_KEY", "mori-table-accessible-trial-2026"),
        "STAFF_USERNAME": os.environ.get("STAFF_USERNAME", "staff"),
        "STAFF_PASSWORD": os.environ.get("STAFF_PASSWORD", "1234"),
        "PUBLIC_BASE_URL": os.environ.get("PUBLIC_BASE_URL", ""),
        "JSON_AS_ASCII": False,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "MAX_CONTENT_LENGTH": 1 * 1024 * 1024,
    }


# ---------------------------------------------------------------------------
# App Factory
# ---------------------------------------------------------------------------


def create_app(db_path: str | None = None, seed_demo: bool = True) -> Flask:
    app = Flask(__name__)
    app.config.update(build_app_config(db_path))
    app.json.ensure_ascii = False
    app.json.sort_keys = False
    init_db(app.config["DB_PATH"], seed=seed_demo)

    # ---------------- DB helpers ----------------

    def get_db():
        if "db" not in g:
            g.db = get_connection(current_app.config["DB_PATH"])
        return g.db

    @app.teardown_appcontext
    def close_db(exception=None):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    def base_url() -> str:
        configured = (current_app.config.get("PUBLIC_BASE_URL") or "").strip()
        if configured:
            return configured.rstrip("/")
        return request.host_url.rstrip("/")

    def notify(db, row, event: str, settings: dict) -> None:
        status_url = f"{base_url()}/r/{row['query_token']}"
        dispatch_notification(db, row, event, settings, status_url)

    def fetch_reservation(db, res_id: int):
        return db.execute("SELECT * FROM reservations WHERE id = ?", (res_id,)).fetchone()

    def fetch_by_code(db, code: str):
        return db.execute(
            "SELECT * FROM reservations WHERE UPPER(booking_code) = ?",
            ((code or "").strip().upper(),),
        ).fetchone()

    def require_customer_token(row, token) -> None:
        expected = row["query_token"] or ""
        provided = str(token or "")
        if not expected or not provided or not hmac.compare_digest(expected, provided):
            raise ApiError(
                "查詢驗證失敗：請使用訂位完成時取得的專屬查詢連結。",
                status=403,
                code="INVALID_TOKEN",
            )

    def conflict(current_row, message: str) -> ApiError:
        status = current_row["status"] if current_row else "UNKNOWN"
        return ApiError(
            message,
            status=409,
            code="INVALID_STATE_TRANSITION",
            current_status=status,
            current_status_label=STATUS_LABELS.get(status, status),
        )

    def ensure_not_terminal(row) -> None:
        if row["status"] in TERMINAL_STATUSES:
            raise conflict(
                row,
                f"此訂位已為「{STATUS_LABELS.get(row['status'], row['status'])}」狀態，無法再執行任何變更。",
            )

    def default_seat_for(row, requested_seat: str) -> str:
        seat = (requested_seat or "").strip()
        if not seat:
            seat = DEFAULT_WHEELCHAIR_SEAT if row["has_wheelchair"] else DEFAULT_REGULAR_SEAT
        if seat not in SEAT_LABELS:
            raise ApiError("請選擇有效的座位區域。", code="INVALID_SEAT", field="assigned_seat")
        if row["has_wheelchair"] and seat not in WHEELCHAIR_FRIENDLY_SEAT_LABELS:
            raise ApiError(
                "此訂位含輪椅需求，僅能安排一樓輪椅友善座位（A1–A3）。",
                code="SEAT_NOT_ACCESSIBLE",
                field="assigned_seat",
            )
        return seat

    # ---------------- 店員登入保護 ----------------

    def staff_login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("staff_logged_in"):
                return redirect(url_for("staff_login"))
            return view(*args, **kwargs)

        return wrapped

    def staff_api_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("staff_logged_in"):
                raise ApiError("未授權存取，請先登入店員帳號。", status=401, code="UNAUTHORIZED")
            return view(*args, **kwargs)

        return wrapped

    # ---------------- 錯誤處理 ----------------

    @app.errorhandler(ApiError)
    def handle_api_error(err: ApiError):
        payload = {"error": err.message, "code": err.code}
        payload.update(err.extra)
        return jsonify(payload), err.status

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "找不到對應的 API 或資料。", "code": "NOT_FOUND"}), 404
        return "<h1>404 找不到頁面</h1><p><a href='/'>回到訂位首頁</a></p>", 404

    @app.errorhandler(405)
    def handle_405(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "不支援的 HTTP 方法。", "code": "METHOD_NOT_ALLOWED"}), 405
        return "<h1>405 不支援的請求方法</h1>", 405

    @app.errorhandler(413)
    def handle_413(err):
        return jsonify({"error": "送出的資料量過大，請縮短備註內容。", "code": "PAYLOAD_TOO_LARGE"}), 413

    # ------------------------------------------------------------------
    # 頁面路由
    # ------------------------------------------------------------------

    @app.route("/")
    def customer_home():
        settings = get_settings(get_db())
        return render_template("customer.html", time_slots=TIME_SLOTS, settings=settings, initial_token="")

    @app.route("/r/<token>")
    def customer_status_link(token: str):
        settings = get_settings(get_db())
        return render_template("customer.html", time_slots=TIME_SLOTS, settings=settings, initial_token=token)

    @app.route("/staff/login", methods=["GET", "POST"])
    def staff_login():
        if request.method == "GET":
            if session.get("staff_logged_in"):
                return redirect(url_for("staff_dashboard"))
            return render_template("staff_login.html", error=None)

        data = request.get_json(silent=True) if request.is_json else request.form
        data = data or {}
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        valid_user = current_app.config["STAFF_USERNAME"]
        valid_pass = current_app.config["STAFF_PASSWORD"]
        if username == valid_user and hmac.compare_digest(password, valid_pass):
            session.clear()
            session["staff_logged_in"] = True
            session["staff_user"] = username
            if request.is_json:
                return jsonify({"ok": True, "redirect": url_for("staff_dashboard")})
            return redirect(url_for("staff_dashboard"))

        error_msg = "帳號或密碼錯誤，請確認後再試（Demo 帳號：staff，密碼：1234）。"
        if request.is_json:
            return jsonify({"error": error_msg, "code": "INVALID_CREDENTIALS"}), 401
        return render_template("staff_login.html", error=error_msg), 401

    @app.route("/staff/logout")
    def staff_logout():
        session.clear()
        return redirect(url_for("staff_login"))

    @app.route("/staff")
    @staff_login_required
    def staff_dashboard():
        return render_template(
            "staff_dashboard.html",
            staff_user=session.get("staff_user", "staff"),
            seats=AVAILABLE_SEATS,
            time_slots=TIME_SLOTS,
        )

    # ------------------------------------------------------------------
    # 公開 API：餐廳資訊 / 訂位建立 / 查詢 / 顧客回覆
    # ------------------------------------------------------------------

    @app.route("/api/restaurant-info", methods=["GET"])
    def api_restaurant_info():
        settings = get_settings(get_db())
        return jsonify(restaurant_info_payload(settings))

    @app.route("/api/reservations", methods=["POST"])
    def api_create_reservation():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ApiError("請以 JSON 格式送出訂位資料。", code="INVALID_JSON")

        customer_name = str(data.get("customer_name") or "").strip()
        if not customer_name:
            raise ApiError("請填寫訂位人姓名。", field="customer_name")
        if len(customer_name) > 40:
            raise ApiError("訂位人姓名請勿超過 40 個字。", field="customer_name")

        phone_raw = str(data.get("phone") or "").strip()
        phone_norm = normalize_phone(phone_raw)
        if not re.fullmatch(r"\d{8,15}", phone_norm):
            raise ApiError("請填寫正確的聯絡手機號碼（8–15 碼數字）。", field="phone")

        dining_date_str = str(data.get("dining_date") or "").strip()
        dining_date_val = parse_date_str(dining_date_str)
        if dining_date_val is None:
            raise ApiError("請選擇有效的用餐日期（格式 YYYY-MM-DD）。", field="dining_date")
        if dining_date_val < date.today():
            raise ApiError("不可預訂過去的日期，請選擇今天或之後的日期。", field="dining_date")

        time_slot = str(data.get("time_slot") or "").strip()
        if time_slot not in TIME_SLOTS:
            raise ApiError("請選擇有效的期望用餐時段。", field="time_slot")
        if dining_date_val == date.today() and is_past_slot(dining_date_val, time_slot):
            raise ApiError("今日此時段已過，請選擇其他時段或日期。", field="time_slot")

        party_size = parse_int_strict(data.get("party_size"))
        if party_size is None or party_size < 1 or party_size > 20:
            raise ApiError("用餐人數須為 1 至 20 人的整數。", field="party_size")

        has_wheelchair = parse_bool(data.get("has_wheelchair", False))
        wheelchair_count = 0
        need_seat_removal = False
        if has_wheelchair:
            raw_count = data.get("wheelchair_count", 1)
            wheelchair_count = 1 if raw_count in (None, "") else parse_int_strict(raw_count)
            if wheelchair_count is None or wheelchair_count < 1:
                raise ApiError("輪椅數量至少需為 1 台。", field="wheelchair_count")
            if wheelchair_count > party_size:
                raise ApiError("輪椅數量不可大於用餐總人數。", field="wheelchair_count")
            need_seat_removal = parse_bool(data.get("need_seat_removal", False))
        else:
            wheelchair_count = 0
            need_seat_removal = False

        raw_tags = data.get("accessibility_tags") or []
        if isinstance(raw_tags, str):
            raw_tags = raw_tags.split(",")
        if not isinstance(raw_tags, list):
            raise ApiError("無障礙需求標籤格式錯誤。", field="accessibility_tags")
        tags: list[str] = []
        for t in raw_tags:
            tag = str(t).strip()
            if not tag:
                continue
            if len(tag) > MAX_TAG_LEN:
                raise ApiError("無障礙需求標籤過長，請縮短後再送出。", field="accessibility_tags")
            if tag not in tags:
                tags.append(tag)
        if len(tags) > MAX_TAGS:
            raise ApiError(f"無障礙需求標籤最多 {MAX_TAGS} 項。", field="accessibility_tags")

        accessibility_notes = str(data.get("accessibility_notes") or "").strip()
        if len(accessibility_notes) > MAX_NOTES_LEN:
            raise ApiError(f"備註內容請勿超過 {MAX_NOTES_LEN} 個字。", field="accessibility_notes")

        db = get_db()
        ts = now_str()
        settings = get_settings(db)
        try:
            booking_code = generate_booking_code(db)
            token = generate_query_token(db)
            cur = db.execute(
                """
                INSERT INTO reservations (
                    booking_code, query_token, customer_name, phone, phone_normalized,
                    dining_date, time_slot, party_size, has_wheelchair, wheelchair_count,
                    need_seat_removal, accessibility_tags, accessibility_notes, status,
                    assigned_seat, suggested_date, suggested_time, staff_note,
                    cancel_reason, cancelled_by, accepted_at, confirmed_at, cancelled_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', '', '', '', '', '', ?, ?)
                """,
                (
                    booking_code, token, customer_name, phone_raw, phone_norm,
                    dining_date_str, time_slot, party_size, 1 if has_wheelchair else 0,
                    wheelchair_count, 1 if need_seat_removal else 0,
                    ",".join(tags), accessibility_notes, STATUS_PENDING, ts, ts,
                ),
            )
            row = fetch_reservation(db, cur.lastrowid)
            notify(db, row, "created", settings)
            db.commit()
        except Exception:
            db.rollback()
            raise

        return jsonify(
            {
                "message": "訂位申請已送出，正在等待店家確認。",
                "reservation": serialize_reservation(row),
            }
        ), 201

    @app.route("/api/reservations/lookup", methods=["GET"])
    def api_lookup_reservations():
        query = str(request.args.get("q") or "").strip()
        if not query:
            raise ApiError("請輸入訂位編號（例如 RES-1001）或手機號碼。", field="q")
        if len(query) > 60:
            raise ApiError("查詢條件過長，請輸入訂位編號或手機號碼。", field="q")

        db = get_db()
        rows = db.execute(
            """
            SELECT * FROM reservations
            WHERE UPPER(booking_code) = ?
               OR (phone_normalized <> '' AND phone_normalized = ?)
            ORDER BY id DESC
            LIMIT 30
            """,
            (query.upper(), normalize_phone(query)),
        ).fetchall()
        if not rows:
            raise ApiError("找不到符合的訂位紀錄，請確認訂位編號或手機號碼是否正確。", status=404, code="NOT_FOUND")
        return jsonify({"reservations": [serialize_reservation(r) for r in rows]})

    @app.route("/api/reservations/by-token/<token>", methods=["GET"])
    def api_get_reservation_by_token(token: str):
        db = get_db()
        row = db.execute("SELECT * FROM reservations WHERE query_token = ?", (token,)).fetchone()
        if not row:
            raise ApiError("找不到此專屬連結對應的訂位紀錄，連結可能已失效。", status=404, code="NOT_FOUND")
        return jsonify({"reservation": serialize_reservation(row)})

    @app.route("/api/reservations/<booking_code>", methods=["GET"])
    def api_get_reservation(booking_code: str):
        db = get_db()
        row = fetch_by_code(db, booking_code)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        require_customer_token(row, request.args.get("token"))
        return jsonify({"reservation": serialize_reservation(row)})

    @app.route("/api/reservations/<booking_code>/respond", methods=["POST"])
    def api_customer_respond(booking_code: str):
        data = request.get_json(silent=True) or {}
        action = str(data.get("action") or "").strip().lower()
        if action not in {"accept", "cancel"}:
            raise ApiError("無效的操作指令，僅支援 accept 或 cancel。", code="INVALID_ACTION")

        db = get_db()
        row = fetch_by_code(db, booking_code)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        token = data.get("token") or request.args.get("token")
        require_customer_token(row, token)

        ts = now_str()
        settings = get_settings(db)

        if action == "accept":
            if row["status"] != STATUS_ALTERNATIVE_OFFERED:
                raise conflict(
                    row,
                    f"目前訂位狀態為「{STATUS_LABELS.get(row['status'], row['status'])}」，"
                    "僅「等待顧客回覆替代時段」的訂位可接受替代時段。",
                )
            new_date = (row["suggested_date"] or row["dining_date"] or "").strip()
            new_time = (row["suggested_time"] or "").strip()
            new_date_val = parse_date_str(new_date)
            if new_date_val is None or new_time not in TIME_SLOTS:
                raise conflict(row, "替代時段資料不完整，請聯繫店家或重新整理頁面。")
            if is_past_slot(new_date_val, new_time):
                raise conflict(row, "替代時段已過期，無法接受；請選擇「無法配合，取消訂位」後重新預訂。")
            seat = row["assigned_seat"] or (
                DEFAULT_WHEELCHAIR_SEAT if row["has_wheelchair"] else DEFAULT_REGULAR_SEAT
            )
            try:
                cur = db.execute(
                    """
                    UPDATE reservations
                    SET status = ?, dining_date = ?, time_slot = ?, assigned_seat = ?,
                        suggested_date = '', suggested_time = '',
                        accepted_at = ?, confirmed_at = ?, updated_at = ?
                    WHERE id = ? AND status = ?
                    """,
                    (STATUS_CONFIRMED, new_date, new_time, seat, ts, ts, ts,
                     row["id"], STATUS_ALTERNATIVE_OFFERED),
                )
                if cur.rowcount == 0:
                    db.rollback()
                    latest = fetch_reservation(db, row["id"])
                    raise conflict(latest, "訂位狀態已被其他操作更新，請重新整理頁面後再試。")
                updated = fetch_reservation(db, row["id"])
                notify(db, updated, "alternative_accepted", settings)
                db.commit()
            except ApiError:
                raise
            except Exception:
                db.rollback()
                raise
            return jsonify({"message": "已接受替代時段，訂位確認完成。", "reservation": serialize_reservation(updated)})

        # action == "cancel"
        if row["status"] in TERMINAL_STATUSES:
            raise conflict(
                row,
                f"此訂位已為「{STATUS_LABELS.get(row['status'], row['status'])}」狀態，無法再取消。",
            )
        if row["status"] == STATUS_ALTERNATIVE_OFFERED:
            cancel_reason = "無法配合替代時段"
        elif row["status"] == STATUS_PENDING:
            cancel_reason = "顧客於確認前取消申請"
        elif row["status"] == STATUS_CONFIRMED:
            cancel_reason = "顧客取消已確認訂位"
        else:
            raise conflict(row, "目前狀態無法取消訂位。")
        expected_status = row["status"]
        try:
            cur = db.execute(
                """
                UPDATE reservations
                SET status = ?, cancel_reason = ?, cancelled_by = 'customer', cancelled_at = ?,
                    suggested_date = '', suggested_time = '', assigned_seat = '', updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (STATUS_CANCELLED, cancel_reason, ts, ts, row["id"], expected_status),
            )
            if cur.rowcount == 0:
                db.rollback()
                latest = fetch_reservation(db, row["id"])
                raise conflict(latest, "訂位狀態已被其他操作更新，請重新整理頁面後再試。")
            updated = fetch_reservation(db, row["id"])
            notify(db, updated, "cancelled_by_customer", settings)
            db.commit()
        except ApiError:
            raise
        except Exception:
            db.rollback()
            raise
        return jsonify({"message": "已取消此筆訂位。", "reservation": serialize_reservation(updated)})

    # ------------------------------------------------------------------
    # 店員 API：清單 / 狀態流轉
    # ------------------------------------------------------------------

    @app.route("/api/staff/reservations", methods=["GET"])
    @staff_api_required
    def api_staff_list_reservations():
        status_filter = str(request.args.get("status") or "all").strip()
        date_filter = str(request.args.get("date") or "").strip()
        wheelchair_only = parse_bool(request.args.get("wheelchair"))

        if status_filter.lower() != "all":
            status_filter = status_filter.upper()
            if status_filter not in VALID_STATUSES:
                raise ApiError("無效的狀態篩選條件。", code="INVALID_FILTER", field="status")
        else:
            status_filter = "all"

        if date_filter:
            if parse_date_str(date_filter) is None:
                raise ApiError("日期篩選格式須為 YYYY-MM-DD。", code="INVALID_FILTER", field="date")

        db = get_db()
        if date_filter:
            base_rows = db.execute(
                "SELECT * FROM reservations WHERE dining_date = ?", (date_filter,)
            ).fetchall()
        else:
            base_rows = db.execute("SELECT * FROM reservations").fetchall()

        stats = {
            "total": len(base_rows),
            "pending": 0,
            "alternative_offered": 0,
            "confirmed": 0,
            "unavailable": 0,
            "cancelled": 0,
            "wheelchair_active": 0,
        }
        for r in base_rows:
            key = {
                STATUS_PENDING: "pending",
                STATUS_ALTERNATIVE_OFFERED: "alternative_offered",
                STATUS_CONFIRMED: "confirmed",
                STATUS_UNAVAILABLE: "unavailable",
                STATUS_CANCELLED: "cancelled",
            }.get(r["status"])
            if key:
                stats[key] += 1
            if r["has_wheelchair"] == 1 and r["status"] not in TERMINAL_STATUSES:
                stats["wheelchair_active"] += 1

        filtered = []
        for r in base_rows:
            if status_filter != "all" and r["status"] != status_filter:
                continue
            if wheelchair_only and r["has_wheelchair"] != 1:
                continue
            filtered.append(r)

        filtered.sort(
            key=lambda r: (
                STATUS_SORT_PRIORITY.get(r["status"], 9),
                0 if r["has_wheelchair"] == 1 else 1,
                r["dining_date"],
                r["time_slot"],
                r["id"],
            )
        )

        return jsonify(
            {
                "reservations": [serialize_reservation(r) for r in filtered],
                "stats": stats,
                "filters": {
                    "status": status_filter,
                    "date": date_filter,
                    "wheelchair": wheelchair_only,
                },
                "server_time": now_str(),
            }
        )

    @app.route("/api/staff/reservations/<int:res_id>/confirm", methods=["POST"])
    @staff_api_required
    def api_staff_confirm(res_id: int):
        data = request.get_json(silent=True) or {}
        db = get_db()
        row = fetch_reservation(db, res_id)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        if row["status"] != STATUS_PENDING:
            raise conflict(
                row,
                f"目前狀態為「{STATUS_LABELS.get(row['status'], row['status'])}」，"
                "僅「待確認」的訂位可執行原時段確認。",
            )
        seat = default_seat_for(row, str(data.get("assigned_seat") or ""))
        settings = get_settings(db)
        staff_note = str(data.get("staff_note") or "").strip()
        if len(staff_note) > MAX_NOTES_LEN:
            raise ApiError(f"確認備註請勿超過 {MAX_NOTES_LEN} 個字。", field="staff_note")
        if not staff_note:
            if row["has_wheelchair"]:
                staff_note = (
                    f"已為您保留一樓「{seat}」，{settings['ramp_title']}可順暢直達，"
                    "桌邊已預留輪椅停靠空間，期待您的光臨。"
                )
            else:
                staff_note = f"已為您安排「{seat}」，期待您的光臨。"

        ts = now_str()
        try:
            cur = db.execute(
                """
                UPDATE reservations
                SET status = ?, assigned_seat = ?, staff_note = ?, confirmed_at = ?,
                    suggested_date = '', suggested_time = '', updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (STATUS_CONFIRMED, seat, staff_note, ts, ts, res_id, STATUS_PENDING),
            )
            if cur.rowcount == 0:
                db.rollback()
                latest = fetch_reservation(db, res_id)
                raise conflict(latest, "訂位狀態已被其他操作更新，請重新整理清單後再試。")
            updated = fetch_reservation(db, res_id)
            notify(db, updated, "confirmed", settings)
            db.commit()
        except ApiError:
            raise
        except Exception:
            db.rollback()
            raise
        return jsonify(
            {"message": f"已確認訂位 {updated['booking_code']}，並記錄模擬通知。", "reservation": serialize_reservation(updated)}
        )

    @app.route("/api/staff/reservations/<int:res_id>/suggest", methods=["POST"])
    @staff_api_required
    def api_staff_suggest(res_id: int):
        data = request.get_json(silent=True) or {}
        db = get_db()
        row = fetch_reservation(db, res_id)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        if row["status"] not in (STATUS_PENDING, STATUS_ALTERNATIVE_OFFERED):
            raise conflict(
                row,
                f"目前狀態為「{STATUS_LABELS.get(row['status'], row['status'])}」，"
                "僅「待確認」或「等待顧客回覆替代時段」的訂位可提供／更新替代時段。",
            )

        suggested_date = str(data.get("suggested_date") or row["dining_date"] or "").strip()
        suggested_date_val = parse_date_str(suggested_date)
        if suggested_date_val is None:
            raise ApiError("請選擇有效的替代日期（格式 YYYY-MM-DD）。", field="suggested_date")
        if suggested_date_val < date.today():
            raise ApiError("替代日期不可早於今天。", field="suggested_date")

        suggested_time = str(data.get("suggested_time") or "").strip()
        if suggested_time not in TIME_SLOTS:
            raise ApiError("請選擇有效的替代時段。", field="suggested_time")
        if suggested_date == row["dining_date"] and suggested_time == row["time_slot"]:
            raise ApiError("替代時段不可與原期望時段相同，請調整日期或時段。", field="suggested_time")
        if suggested_date == date.today() and is_past_slot(suggested_date_val, suggested_time):
            raise ApiError("替代時段已過，請選擇其他時段或日期。", field="suggested_time")

        seat = default_seat_for(row, str(data.get("assigned_seat") or ""))
        settings = get_settings(db)
        staff_note = str(data.get("staff_note") or "").strip()
        if len(staff_note) > MAX_NOTES_LEN:
            raise ApiError(f"替代時段說明請勿超過 {MAX_NOTES_LEN} 個字。", field="staff_note")
        if not staff_note:
            staff_note = (
                f"原時段 {row['dining_date']} {row['time_slot']} 暫無合適座位，"
                f"誠摯建議改為 {suggested_date} {suggested_time}（為您保留 {seat}），請問是否方便配合？"
            )

        ts = now_str()
        try:
            cur = db.execute(
                """
                UPDATE reservations
                SET status = ?, suggested_date = ?, suggested_time = ?, assigned_seat = ?,
                    staff_note = ?, updated_at = ?
                WHERE id = ? AND status IN (?, ?)
                """,
                (STATUS_ALTERNATIVE_OFFERED, suggested_date, suggested_time, seat,
                 staff_note, ts, res_id, STATUS_PENDING, STATUS_ALTERNATIVE_OFFERED),
            )
            if cur.rowcount == 0:
                db.rollback()
                latest = fetch_reservation(db, res_id)
                raise conflict(latest, "訂位狀態已被其他操作更新，請重新整理清單後再試。")
            updated = fetch_reservation(db, res_id)
            notify(db, updated, "alternative_offered", settings)
            db.commit()
        except ApiError:
            raise
        except Exception:
            db.rollback()
            raise
        action_label = "更新" if row["status"] == STATUS_ALTERNATIVE_OFFERED else "提出"
        return jsonify(
            {
                "message": f"已{action_label}替代時段 {suggested_date} {suggested_time}，等待顧客回覆。",
                "reservation": serialize_reservation(updated),
            }
        )

    @app.route("/api/staff/reservations/<int:res_id>/unavailable", methods=["POST"])
    @staff_api_required
    def api_staff_unavailable(res_id: int):
        data = request.get_json(silent=True) or {}
        db = get_db()
        row = fetch_reservation(db, res_id)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        if row["status"] != STATUS_PENDING:
            raise conflict(
                row,
                f"目前狀態為「{STATUS_LABELS.get(row['status'], row['status'])}」，"
                "僅「待確認」的訂位可標記為無法安排；其他狀態請使用取消訂位。",
            )
        staff_note = str(data.get("staff_note") or "").strip()
        if len(staff_note) > MAX_NOTES_LEN:
            raise ApiError(f"婉拒原因請勿超過 {MAX_NOTES_LEN} 個字。", field="staff_note")
        if not staff_note:
            staff_note = (
                "非常抱歉，該時段一樓輪椅友善座位與全區桌位皆已額滿，"
                "建議您另擇其他日期或時段預約，我們將優先為您安排。"
            )
        settings = get_settings(db)
        ts = now_str()
        try:
            cur = db.execute(
                """
                UPDATE reservations
                SET status = ?, staff_note = ?, assigned_seat = '',
                    suggested_date = '', suggested_time = '', updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (STATUS_UNAVAILABLE, staff_note, ts, res_id, STATUS_PENDING),
            )
            if cur.rowcount == 0:
                db.rollback()
                latest = fetch_reservation(db, res_id)
                raise conflict(latest, "訂位狀態已被其他操作更新，請重新整理清單後再試。")
            updated = fetch_reservation(db, res_id)
            notify(db, updated, "unavailable", settings)
            db.commit()
        except ApiError:
            raise
        except Exception:
            db.rollback()
            raise
        return jsonify(
            {"message": f"已將 {updated['booking_code']} 標記為無法安排。", "reservation": serialize_reservation(updated)}
        )

    @app.route("/api/staff/reservations/<int:res_id>/cancel", methods=["POST"])
    @staff_api_required
    def api_staff_cancel(res_id: int):
        data = request.get_json(silent=True) or {}
        db = get_db()
        row = fetch_reservation(db, res_id)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        if row["status"] not in (STATUS_ALTERNATIVE_OFFERED, STATUS_CONFIRMED):
            raise conflict(
                row,
                f"目前狀態為「{STATUS_LABELS.get(row['status'], row['status'])}」，"
                "僅「等待顧客回覆替代時段」或「已確認」的訂位可由店員取消。",
            )
        settings = get_settings(db)
        staff_note = str(data.get("staff_note") or "").strip()
        if len(staff_note) > MAX_NOTES_LEN:
            raise ApiError(f"取消原因請勿超過 {MAX_NOTES_LEN} 個字。", field="staff_note")
        if not staff_note:
            staff_note = "因店內臨時狀況，很抱歉需取消您的訂位，建議您改選其他日期或時段。"
        expected_status = row["status"]
        cancel_reason = (
            "店家取消替代時段安排" if expected_status == STATUS_ALTERNATIVE_OFFERED else "店家取消已確認訂位"
        )
        ts = now_str()
        try:
            cur = db.execute(
                """
                UPDATE reservations
                SET status = ?, cancel_reason = ?, cancelled_by = 'staff', cancelled_at = ?,
                    staff_note = ?, assigned_seat = '', suggested_date = '', suggested_time = '',
                    updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (STATUS_CANCELLED, cancel_reason, ts, staff_note, ts, res_id, expected_status),
            )
            if cur.rowcount == 0:
                db.rollback()
                latest = fetch_reservation(db, res_id)
                raise conflict(latest, "訂位狀態已被其他操作更新（顧客可能已回覆），請重新整理清單後再試。")
            updated = fetch_reservation(db, res_id)
            notify(db, updated, "cancelled_by_staff", settings)
            db.commit()
        except ApiError:
            raise
        except Exception:
            db.rollback()
            raise
        return jsonify(
            {"message": f"已取消訂位 {updated['booking_code']}。", "reservation": serialize_reservation(updated)}
        )

    @app.route("/api/staff/reservations/<int:res_id>/notifications", methods=["GET"])
    @staff_api_required
    def api_staff_reservation_notifications(res_id: int):
        db = get_db()
        row = fetch_reservation(db, res_id)
        if not row:
            raise ApiError("找不到該筆訂位紀錄。", status=404, code="NOT_FOUND")
        rows = db.execute(
            "SELECT * FROM notifications WHERE reservation_id = ? ORDER BY id DESC",
            (res_id,),
        ).fetchall()
        return jsonify(
            {
                "reservation": serialize_reservation(row),
                "notifications": [serialize_notification(r) for r in rows],
            }
        )

    # ------------------------------------------------------------------
    # 店員 API：餐廳無障礙資訊設定 / Demo 重置
    # ------------------------------------------------------------------

    @app.route("/api/staff/settings", methods=["GET", "PUT"])
    @staff_api_required
    def api_staff_settings():
        db = get_db()
        if request.method == "GET":
            return jsonify({"settings": get_settings(db)})

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ApiError("請以 JSON 格式送出設定資料。", code="INVALID_JSON")
        updates = {}
        limits = {
            "restaurant_name": 60, "address": 120, "phone": 30,
            "ramp_title": 80, "table_title": 80, "restroom_title": 80,
            "ramp_detail": 400, "table_detail": 400, "restroom_detail": 400,
        }
        for field in SETTINGS_FIELDS:
            value = str(data.get(field) or "").strip()
            if not value:
                raise ApiError("所有餐廳無障礙資訊欄位皆為必填。", code="VALIDATION_ERROR", field=field)
            if len(value) > limits.get(field, 200):
                raise ApiError(f"欄位內容過長（上限 {limits.get(field, 200)} 字）。", code="VALIDATION_ERROR", field=field)
            updates[field] = value
        settings = update_settings(db, updates)
        return jsonify({"message": "餐廳無障礙資訊已更新，前台預覽與動線指引將同步套用。", "settings": settings})

    @app.route("/api/staff/demo/reset", methods=["POST"])
    @staff_api_required
    def api_staff_demo_reset():
        db = get_db()
        try:
            seed_demo_data(db, force=True, base_url=base_url())
            db.commit()
        except Exception:
            db.rollback()
            raise
        return jsonify({"ok": True, "message": "已重置為初始 6 筆 Demo 測試資料（餐廳設定保留）。"})

    return app


# 給 `flask --app app run` 或 WSGI 伺服器使用
app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    print("=" * 60)
    print("  森食光・無障礙餐廳訂位改善系統已啟動")
    print(f"  顧客端首頁：http://127.0.0.1:{port}/")
    print(f"  店員端後台：http://127.0.0.1:{port}/staff/login  (staff / 1234)")
    print("=" * 60)
    app.run(host="127.0.0.1", port=port, debug=debug)
