from datetime import datetime, timedelta
from math import ceil
from typing import Any

from app.database import MySQLConnection, db_session
from app.services.alipay_service import get_alipay_config
from app.services.pricing import build_order_pricing_payload, get_campaign_deadline, load_pricing_settings
from app.services.tasks import make_no
from app.utils.time import now, now_iso
from app.services.alipay_service import (
    close_order as alipay_close_order,
    get_alipay_notify_url,
    trade_precreate,
    trade_query,
    trade_refund,
    trade_refund_query,
)
from app.services.wechatpay_service import (
    close_order as wechat_close_order,
    get_wechatpay_config,
    get_wechat_notify_url,
    trade_native_precreate,
    trade_query as wechat_trade_query,
)


def start_checkout_offer(task_no: str, locale: str | None = None) -> dict[str, Any]:
    with db_session() as conn:
        if isinstance(conn, MySQLConnection):
            task = conn.execute("SELECT * FROM tasks WHERE task_no = ? FOR UPDATE", (task_no,)).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE")
            task = conn.execute("SELECT * FROM tasks WHERE task_no = ?", (task_no,)).fetchone()
        if not task or task["deleted_at"]:
            raise ValueError("TASK_NOT_FOUND")
        if task["unlock_status"] != "locked" or task["status"] not in {"awaiting_payment", "completed"}:
            return {"pricing": None, "promo_expires_at": None}

        current = now()
        settings = load_pricing_settings(conn)
        pricing = build_order_pricing_payload(settings, task["b_file_count"], current_time=current, locale=locale)
        deadline = _task_promo_deadline(conn, task)
        if pricing["promo_active"] and deadline is None:
            deadline = current + timedelta(seconds=pricing["promo_order_countdown_seconds"])
        if deadline is not None:
            deadline = _limit_to_campaign(deadline, settings).replace(microsecond=0)
        deadline_text = deadline.isoformat() if deadline is not None else None
        if deadline_text != task["promo_expires_at"]:
            conn.execute(
                "UPDATE tasks SET promo_expires_at = ? WHERE id = ?",
                (deadline_text, task["id"]),
            )
        if deadline is not None and deadline <= current:
            pricing = _standard_pricing(settings, pricing, current, locale)
        pricing["server_now"] = current.isoformat(timespec="milliseconds")
        return {"pricing": pricing, "promo_expires_at": deadline_text}


def _task_promo_deadline(conn, task) -> datetime | None:
    deadline = _parse_order_datetime(task["promo_expires_at"])
    if deadline is not None:
        return deadline
    # 已生成的旧优惠订单沿用原截止时间。
    row = conn.execute(
        "SELECT MIN(promo_expires_at) AS deadline FROM orders WHERE task_id = ?",
        (task["id"],),
    ).fetchone()
    return _parse_order_datetime(row["deadline"])


def _limit_to_campaign(deadline: datetime, settings: dict[str, Any]) -> datetime:
    campaign_deadline = get_campaign_deadline(settings)
    if campaign_deadline is not None:
        return min(deadline, campaign_deadline)
    return deadline


def _standard_pricing(settings, pricing, current, locale):
    return build_order_pricing_payload(
        settings,
        pricing["b_file_count"],
        effective_unit_price_cents=pricing["original_unit_price_cents"],
        current_time=current,
        locale=locale,
    )


def create_order(
    task_no: str,
    contact: str,
    pay_channel: str = "alipay",
    client_ip: str = "127.0.0.1",
    locale: str | None = None,
    *,
    expected_amount_cents: int | None = None,
) -> dict[str, Any]:
    if not contact.strip():
        raise ValueError("VALIDATION_ERROR")
    pay_channel = (pay_channel or "alipay").strip().lower()
    if pay_channel not in {"alipay", "wechat"}:
        raise ValueError("UNSUPPORTED_PAY_CHANNEL")
    if pay_channel == "wechat" and not bool(get_wechatpay_config()["enabled"]):
        raise ValueError("PAY_CHANNEL_DISABLED")
    if pay_channel == "alipay" and not bool(get_alipay_config()["enabled"]):
        raise ValueError("PAY_CHANNEL_DISABLED")
    with db_session() as conn:
        task = conn.execute("SELECT * FROM tasks WHERE task_no = ?", (task_no,)).fetchone()
        if not task or task["deleted_at"]:
            raise ValueError("TASK_NOT_FOUND")
        if task["unlock_status"] != "locked":
            raise ValueError("VALIDATION_ERROR")
        pricing_settings = load_pricing_settings(conn)
        existing_paid = conn.execute(
            "SELECT * FROM orders WHERE task_id = ? AND status = 'paid' ORDER BY id DESC LIMIT 1",
            (task["id"],),
        ).fetchone()
        if existing_paid:
            return _order_payload(existing_paid, task, pricing_settings, locale=locale)

        pending_orders = conn.execute(
            "SELECT * FROM orders WHERE task_id = ? AND status = 'pending' ORDER BY id DESC",
            (task["id"],),
        ).fetchall()
        active_promo_order = next(
            (
                pending_order
                for pending_order in pending_orders
                if pending_order["qr_code_url"]
                and pending_order["promo_expires_at"]
                and not _promo_deadline_passed(pending_order["promo_expires_at"])
            ),
            None,
        )
        if active_promo_order:
            if expected_amount_cents is not None and active_promo_order["amount_cents"] != expected_amount_cents:
                raise ValueError("PRICE_CHANGED")
            return _order_payload(active_promo_order, task, pricing_settings, locale=locale)

        order_created_at = now()
        pricing_payload = build_order_pricing_payload(
            pricing_settings, task["b_file_count"], current_time=order_created_at, locale=locale
        )
        task_deadline = _task_promo_deadline(conn, task)
        promo_deadline = None
        if pricing_payload["promo_active"]:
            deadline = task_deadline or order_created_at + timedelta(seconds=pricing_payload["promo_order_countdown_seconds"])
            deadline = _limit_to_campaign(deadline, pricing_settings).replace(microsecond=0)
            minimum_window = timedelta(seconds=62 if pay_channel == "wechat" else 60)
            if deadline - order_created_at >= minimum_window:
                promo_deadline = deadline
            elif task["promo_expires_at"] and deadline > order_created_at:
                raise ValueError("PROMO_WINDOW_TOO_SHORT")
            else:
                pricing_payload = _standard_pricing(pricing_settings, pricing_payload, order_created_at, locale)

        unit_price = pricing_payload["effective_unit_price_cents"]
        amount = pricing_payload["effective_amount_cents"]
        if expected_amount_cents is not None and amount != expected_amount_cents:
            raise ValueError("PRICE_CHANGED")
        promo_expires_at = promo_deadline.isoformat() if promo_deadline is not None else None

        if pending_orders:
            for pending_order in pending_orders:
                _best_effort_close_remote_order(pending_order)
            conn.execute(
                """
                UPDATE orders
                SET status = 'closed', closed_at = ?, error_message = ?, updated_at = ?
                WHERE task_id = ? AND status = 'pending'
                """,
                (now_iso(), "用户重新生成支付二维码，旧订单已自动关闭", now_iso(), task["id"]),
            )
        amount_yuan = amount / 100.0
        order_no = make_no("O")
        order_error_message = None
        try:
            if pay_channel == "wechat":
                wechat_res = trade_native_precreate(
                    out_trade_no=order_no,
                    total_fee=amount,
                    body=f"BSCC标书查重解锁-{task_no}",
                    notify_url=get_wechat_notify_url(),
                    client_ip=client_ip or "127.0.0.1",
                    time_expire=promo_deadline.strftime("%Y%m%d%H%M%S") if promo_deadline is not None else None,
                )
                qr_code_url = wechat_res.get("code_url")
                if not qr_code_url:
                    order_error_message = "微信支付未返回可用的扫码串，请检查商户配置"
            else:
                alipay_res = trade_precreate(
                    out_trade_no=order_no,
                    total_amount=amount_yuan,
                    subject=f"BSCC标书查重解锁-{task_no}",
                    notify_url=get_alipay_notify_url(),
                    qr_code_timeout_express=(
                        f"{max(1, ceil((promo_deadline - order_created_at).total_seconds() / 60))}m"
                        if promo_deadline is not None
                        else None
                    ),
                )
                qr_code_url = alipay_res.get("qr_code")
                if not qr_code_url:
                    order_error_message = "支付宝未返回可用的扫码串，请检查应用配置"
        except Exception as e:
            print(f"{pay_channel} 预下单失败: {e}")
            qr_code_url = None
            pay_label = "微信支付" if pay_channel == "wechat" else "支付宝"
            order_error_message = f"{pay_label}预下单失败：{e}"

        conn.execute(
            """
            INSERT INTO orders (
              order_no, task_id, contact, status, b_file_count, unit_price_cents, amount_cents,
              pay_channel, qr_code_url, promo_expires_at, error_message, created_at, updated_at
            )
            VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_no,
                task["id"],
                contact,
                task["b_file_count"],
                unit_price,
                amount,
                pay_channel,
                qr_code_url,
                promo_expires_at,
                order_error_message,
                order_created_at.isoformat(timespec="seconds"),
                now_iso(),
            ),
        )
        conn.execute("UPDATE tasks SET contact = ?, updated_at = ? WHERE id = ?", (contact, now_iso(), task["id"]))
        order = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
        return _order_payload(order, task, pricing_settings, locale=locale)


def get_order_status(order_no: str) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT o.*, t.task_no, t.unlock_status
            FROM orders o JOIN tasks t ON t.id = o.task_id
            WHERE o.order_no = ?
            """,
            (order_no,),
        ).fetchone()
        if not row:
            raise ValueError("ORDER_NOT_FOUND")
            
        # 如果订单是待支付状态，尝试主动查询第三方支付最新状态
        if row["status"] == "pending":
            remote_order_closed = False
            try:
                if row["pay_channel"] == "wechat":
                    wechat_res = wechat_trade_query(order_no)
                    if wechat_res.get("trade_state") == "SUCCESS":
                        return mark_order_paid(order_no)
                    remote_order_closed = wechat_res.get("trade_state") == "CLOSED"
                else:
                    alipay_res = trade_query(order_no)
                    trade_status = alipay_res.get("trade_status")
                    if trade_status in ("TRADE_SUCCESS", "TRADE_FINISHED"):
                        return mark_order_paid(order_no)
                    remote_order_closed = trade_status == "TRADE_CLOSED"
            except Exception:
                pass

            if _promo_deadline_passed(row["promo_expires_at"]):
                if remote_order_closed or _close_remote_order(row):
                    closed_at = now_iso()
                    conn.execute(
                        """
                        UPDATE orders
                        SET status = 'closed', closed_at = ?, error_message = ?, updated_at = ?
                        WHERE order_no = ? AND status = 'pending'
                        """,
                        (closed_at, "优惠倒计时已结束，优惠订单已关闭", closed_at, order_no),
                    )
                    row = conn.execute(
                        """
                        SELECT o.*, t.task_no, t.unlock_status
                        FROM orders o JOIN tasks t ON t.id = o.task_id
                        WHERE o.order_no = ?
                        """,
                        (order_no,),
                    ).fetchone()

        pricing_settings = load_pricing_settings(conn)
        pricing_payload = build_order_pricing_payload(
            pricing_settings,
            row["b_file_count"],
            effective_unit_price_cents=row["unit_price_cents"],
            effective_amount_cents=row["amount_cents"],
            locale="zh-CN",
        )
        return {
            "order_no": row["order_no"],
            "task_no": row["task_no"],
            "status": row["status"],
            "unlock_status": row["unlock_status"],
            "paid_at": row["paid_at"],
            "pay_channel": row["pay_channel"],
            "promo_expires_at": row["promo_expires_at"],
            "amount_cents": row["amount_cents"],
            "b_file_count": row["b_file_count"],
            "pricing": pricing_payload,
        }


def close_recent_expired_alipay_offers() -> None:
    current = now()
    with db_session() as conn:
        orders = conn.execute(
            """
            SELECT order_no FROM orders
            WHERE status = 'pending' AND pay_channel = 'alipay' AND qr_code_url IS NOT NULL
              AND promo_expires_at BETWEEN ? AND ?
            ORDER BY promo_expires_at DESC
            LIMIT 20
            """,
            ((current - timedelta(minutes=2)).isoformat(timespec="seconds"), current.isoformat(timespec="seconds")),
        ).fetchall()
    for order in orders:
        get_order_status(order["order_no"])


def mark_order_paid(order_no: str, admin_user_id: int | None = None) -> dict[str, Any]:
    with db_session() as conn:
        order = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
        if not order:
            raise ValueError("ORDER_NOT_FOUND")
        if order["status"] == "paid":
            # 已经支付过，直接返回状态（幂等）
            return get_order_status(order_no)
            
        conn.execute(
            "UPDATE orders SET status = 'paid', paid_at = ?, error_message = NULL, updated_at = ? WHERE id = ?",
            (now_iso(), now_iso(), order["id"]),
        )
        conn.execute(
            "UPDATE tasks SET unlock_status = 'unlocked', status = 'completed', updated_at = ? WHERE id = ?",
            (now_iso(), order["task_id"]),
        )
        conn.execute(
            """
            INSERT INTO operation_logs (admin_user_id, action, target_type, target_id, detail_json, created_at)
            VALUES (?, 'mark_paid', 'order', ?, NULL, ?)
            """,
            (admin_user_id, order_no, now_iso()),
        )
    return get_order_status(order_no)


def _order_payload(order, task, pricing_settings: dict[str, Any], *, locale: str | None = None) -> dict[str, Any]:
    return {
        "order_no": order["order_no"],
        "task_no": task["task_no"],
        "amount_cents": order["amount_cents"],
        "b_file_count": order["b_file_count"],
        "qr_code_url": order["qr_code_url"],
        "payment_message": order["error_message"],
        "status": order["status"],
        "pay_channel": order["pay_channel"],
        "promo_expires_at": order["promo_expires_at"],
        "pricing": build_order_pricing_payload(
            pricing_settings,
            order["b_file_count"],
            effective_unit_price_cents=order["unit_price_cents"],
            effective_amount_cents=order["amount_cents"],
            locale=locale,
        ),
    }


def _parse_order_datetime(value: str | None) -> datetime | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    try:
        parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=now().tzinfo)
    return parsed


def _promo_deadline_passed(value: str | None, current_time: datetime | None = None) -> bool:
    deadline = _parse_order_datetime(value)
    if not deadline:
        return False
    return deadline <= (current_time or now())


def _close_remote_order(order) -> bool:
    try:
        if order["pay_channel"] == "wechat":
            created_time = _parse_order_datetime(order["created_at"])
            current_time = now()
            if not created_time or current_time - created_time < timedelta(minutes=5):
                return False
            result = wechat_close_order(order["order_no"])
            return result.get("return_code") == "SUCCESS" and result.get("result_code") == "SUCCESS"
        result = alipay_close_order(order["order_no"])
        return str(result.get("code") or "") == "10000"
    except Exception:
        return False


def _best_effort_close_remote_order(order) -> None:
    _close_remote_order(order)
