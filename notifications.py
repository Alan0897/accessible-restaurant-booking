"""模組化通知介面。

本機試行階段不實際串接簡訊／Email／LINE，而是：
1. 定義統一的 Channel 介面（send(recipient, message)），未來可直接替換成真實供應商。
2. 每次狀態事件都寫入 notifications 資料表，作為「模擬發送紀錄」供店員端查看。
"""
from __future__ import annotations

import sqlite3

from database import STATUS_LABELS, now_str

CHANNEL_LABELS = {"sms": "簡訊", "email": "Email", "line": "LINE 官方帳號"}

EVENT_LABELS = {
    "created": "新訂位申請",
    "alternative_offered": "提供／更新替代時段",
    "alternative_accepted": "顧客接受替代時段",
    "confirmed": "訂位確認",
    "unavailable": "無法安排",
    "cancelled_by_customer": "顧客取消",
    "cancelled_by_staff": "店員取消",
}


class BaseChannel:
    """通知通道介面。正式上線時只需實作 send() 並註冊到 CHANNELS。"""

    channel = "base"
    label = "Base"

    def send(self, recipient: str, message: str) -> dict:
        raise NotImplementedError


class SmsChannel(BaseChannel):
    channel = "sms"
    label = "簡訊"

    def send(self, recipient: str, message: str) -> dict:
        # TODO(上線): 串接簡訊供應商 API（例如三竹、Twilio）
        return {"ok": True, "provider": "mock-sms", "detail": "本機試行：模擬發送簡訊"}


class EmailChannel(BaseChannel):
    channel = "email"
    label = "Email"

    def send(self, recipient: str, message: str) -> dict:
        # TODO(上線): 串接 SMTP / SendGrid
        return {"ok": True, "provider": "mock-email", "detail": "本機試行：模擬發送 Email"}


class LineChannel(BaseChannel):
    channel = "line"
    label = "LINE 官方帳號"

    def send(self, recipient: str, message: str) -> dict:
        # TODO(上線): 串接 LINE Messaging API push message
        return {"ok": True, "provider": "mock-line", "detail": "本機試行：模擬 LINE 推播"}


CHANNELS: dict[str, BaseChannel] = {
    "sms": SmsChannel(),
    "email": EmailChannel(),
    "line": LineChannel(),
}


def _compose_message(event: str, res: sqlite3.Row, settings: dict, status_url: str) -> str:
    name = settings.get("restaurant_name", "餐廳")
    head = f"【{name}】{res['customer_name']}您好，"
    when = f"{res['dining_date']} {res['time_slot']}"
    party = f"{res['party_size']} 位"
    seat = res["assigned_seat"] or "一樓座位區"

    if event == "created":
        return f"{head}已收到您的訂位申請 {res['booking_code']}：{when}，{party}。專屬查詢頁：{status_url}"
    if event == "alternative_offered":
        offered = f"{res['suggested_date'] or res['dining_date']} {res['suggested_time']}"
        note = f" 店家說明：{res['staff_note']}" if res["staff_note"] else ""
        return (
            f"{head}原期望時段 {when} 目前無法安排，為您保留替代時段 {offered}（{seat}）。"
            f"{note} 請點擊專屬連結回覆是否接受：{status_url}"
        )
    if event == "alternative_accepted":
        return (
            f"{head}已收到您接受替代時段，訂位確認：{when}，{party}，座位：{seat}。"
            f"入店與無障礙動線指引：{status_url}"
        )
    if event == "confirmed":
        return (
            f"{head}您的訂位 {res['booking_code']} 已確認！{when}，{party}，座位：{seat}。"
            f"入店與無障礙動線指引：{status_url}"
        )
    if event == "unavailable":
        note = res["staff_note"] or "目前該時段無合適座位。"
        return f"{head}很抱歉，目前無法安排 {when} 的訂位。{note} 可重新選擇其他日期／時段：{status_url}"
    if event == "cancelled_by_customer":
        reason = res["cancel_reason"] or "顧客取消"
        return f"{head}您的訂位 {res['booking_code']} 已取消（{reason}）。如需重新訂位：{status_url}"
    if event == "cancelled_by_staff":
        note = res["staff_note"] or "店家通知取消訂位。"
        return f"{head}很抱歉，您的訂位 {res['booking_code']}（原 {when}）已由店家取消。{note} 可重新訂位：{status_url}"
    return f"{head}您的訂位 {res['booking_code']} 狀態已更新為「{STATUS_LABELS.get(res['status'], res['status'])}」：{status_url}"


def log_notification(conn: sqlite3.Connection, reservation_id: int, channel: str, event: str,
                     recipient: str, message: str, provider: str = "mock",
                     status: str = "mocked") -> int:
    cur = conn.execute(
        """
        INSERT INTO notifications (
            reservation_id, channel, event, recipient, message, provider, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (reservation_id, channel, event, recipient, message, provider, status, now_str()),
    )
    return cur.lastrowid


def dispatch_notification(conn: sqlite3.Connection, res: sqlite3.Row, event: str,
                          settings: dict, status_url: str,
                          channels: tuple[str, ...] = ("sms",)) -> list[dict]:
    """依事件產生通知內容，透過對應 Channel 模擬發送並寫入通知紀錄。

    目前顧客僅提供手機，因此預設走 SMS；Email / LINE 介面已預留，
    未來只要在訂位資料加入對應聯絡方式並調整 channels 即可啟用。
    """
    message = _compose_message(event, res, settings, status_url)
    results: list[dict] = []
    for channel_name in channels:
        channel = CHANNELS.get(channel_name)
        if channel is None:
            continue
        result = channel.send(res["phone"], message)
        notif_id = log_notification(
            conn,
            res["id"],
            channel_name,
            event,
            res["phone"],
            message,
            provider=result.get("provider", "mock"),
            status="mocked" if result.get("ok") else "failed",
        )
        results.append({"id": notif_id, "channel": channel_name, "event": event, "message": message})
    return results


def serialize_notification(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "reservation_id": row["reservation_id"],
        "channel": row["channel"],
        "channel_label": CHANNEL_LABELS.get(row["channel"], row["channel"]),
        "event": row["event"],
        "event_label": EVENT_LABELS.get(row["event"], row["event"]),
        "recipient": row["recipient"],
        "message": row["message"],
        "provider": row["provider"],
        "status": row["status"],
        "created_at": row["created_at"],
    }
