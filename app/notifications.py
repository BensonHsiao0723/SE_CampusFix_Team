"""站內通知（導覽列的鈴鐺）與手機 App 安裝（PWA）用的路由。"""
import os

from flask import Blueprint, current_app, g, redirect, render_template, request, send_file, url_for

from .activity import unread_count
from .auth import login_required
from .db import get_db

bp = Blueprint("notifications", __name__)


@bp.app_context_processor
def inject_unread():
    """每一頁都可以用 unread_notifications 顯示鈴鐺上的數字。"""
    if getattr(g, "user", None) is None:
        return {"unread_notifications": 0}
    try:
        return {"unread_notifications": unread_count(g.user["id"])}
    except Exception:  # noqa: BLE001  錯誤頁面（例如資料庫連不上）也要能顯示
        return {"unread_notifications": 0}


@bp.route("/notifications")
@login_required
def inbox():
    rows = get_db().execute(
        "SELECT n.id, n.kind, n.status, n.is_read, n.created_at, n.report_id, r.title"
        " FROM notifications n LEFT JOIN reports r ON r.id = n.report_id"
        " WHERE n.user_id = ? ORDER BY n.id DESC LIMIT 100",
        (g.user["id"],),
    ).fetchall()
    return render_template("notifications.html", notifications=rows)


@bp.route("/notifications/read", methods=["POST"])
@login_required
def mark_read():
    db = get_db()
    db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (g.user["id"],))
    db.commit()
    return redirect(url_for("notifications.inbox"))


@bp.route("/notifications/<int:notification_id>")
@login_required
def open_notification(notification_id):
    """點通知：標成已讀，然後打開那筆報修。"""
    db = get_db()
    row = db.execute("SELECT report_id FROM notifications WHERE id = ? AND user_id = ?",
                     (notification_id, g.user["id"])).fetchone()
    if row is None:
        return redirect(url_for("notifications.inbox"))
    db.execute("UPDATE notifications SET is_read = 1 WHERE id = ?", (notification_id,))
    db.commit()
    if row["report_id"]:
        return redirect(url_for("reports.detail", report_id=row["report_id"]) + "#timeline")
    return redirect(url_for("notifications.inbox"))


# ---------------------------------------------------------------- PWA

@bp.route("/sw.js")
def service_worker():
    """Service worker 要放在網站根目錄才能管到整個網站（Vercel 上由 public/sw.js 直接提供）。"""
    path = os.path.join(current_app.config["PROJECT_ROOT"], "public", "sw.js")
    resp = send_file(path, mimetype="text/javascript", max_age=0)
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@bp.route("/offline")
def offline():
    return render_template("offline.html")


@bp.route("/lang/<code>")
def switch_language(code):
    """切換語言後回到原本的頁面（語言記在 cookie，見 i18n.py）。"""
    target = request.args.get("next", "")
    if not (target.startswith("/") and not target.startswith("//")):
        target = url_for("reports.list_reports")
    sep = "&" if "?" in target else "?"
    return redirect(f"{target}{sep}lang={code if code in ('en', 'zh') else 'en'}")
