"""職員端：管理報修（CF-13，權限見 CF-12），以及期末加的功能：
篩選／排序／分頁、優先級與指派、處理時限（SLA）、統計分析、CSV 匯出、QR Code、管理者後台、逾期提醒。"""
import csv
import functools
import hmac
import io
import os
from collections import Counter
from datetime import timedelta

import qrcode
import qrcode.image.svg
from flask import (Blueprint, Response, abort, current_app, flash, g, redirect, render_template,
                   request, url_for)
from markupsafe import Markup
from werkzeug.security import generate_password_hash

from .activity import (PRIORITIES, PRIORITY_RANK, SLA_DAYS, add_event, due_at, is_overdue,
                       now_local, notify, parse_ts, staff_ids)
from .auth import EMAIL_RE, MIN_PASSWORD, USERNAME_RE, staff_required
from .constants import (CATEGORIES, LOCATIONS, ROLE_STAFF, ROLE_STUDENT, STATUS_RESOLVED,
                        STATUSES)
from .db import get_db
from .i18n import gettext as _
from .mail import send_email
from .reports import PAGE_SIZE, page_arg

bp = Blueprint("staff", __name__, url_prefix="/staff")

# 錯誤訊息集中放這裡，測試也用同一段文字比對
NOTE_REQUIRED_MESSAGE = "A resolution note is required when the status is Resolved."
INVALID_STATUS_MESSAGE = "Please choose a valid status."

SORTS = {
    "newest": "Newest first",
    "oldest": "Oldest first",
    "priority": "Priority",
    "votes": "Most affected (+1)",
    "updated": "Recently updated",
}


def admin_required(view):
    """管理者（is_admin 的職員）才能進入。"""
    @functools.wraps(view)
    def wrapped(**kwargs):
        if g.user is None or g.user["role"] != ROLE_STAFF or not g.user["is_admin"]:
            abort(403)
        return view(**kwargs)
    return wrapped


def safe_next(default):
    """表單送出後回到原本的頁面（只接受站內路徑）。"""
    target = request.form.get("next", "")
    if target.startswith("/") and not target.startswith("//"):
        return target
    return default


# ---------------------------------------------------------------- 管理頁（篩選、排序、分頁）

def staff_filters():
    args = request.args
    f = {
        "q": args.get("q", "").strip(),
        "status": args.get("status", "").strip(),
        "location": args.get("location", "").strip(),
        "category": args.get("category", "").strip(),
        "priority": args.get("priority", "").strip(),
        "assignee": args.get("assignee", "").strip(),
        "overdue": args.get("overdue", "") == "1",
        "sort": args.get("sort", "newest"),
    }
    if f["status"] == "open":
        pass  # 「未結案」= Submitted + In Progress
    elif f["status"] not in STATUSES:
        f["status"] = ""
    for key, allowed in (("location", LOCATIONS), ("category", CATEGORIES),
                         ("priority", PRIORITIES)):
        if f[key] not in allowed:
            f[key] = ""
    if f["sort"] not in SORTS:
        f["sort"] = "newest"
    return f


def filtered_reports(f):
    sql = ("SELECT r.*, a.username AS assignee_name,"
           " (SELECT COUNT(*) FROM report_votes v WHERE v.report_id = r.id) AS votes"
           " FROM reports r LEFT JOIN users a ON a.id = r.assignee_id")
    cond, params = [], []
    if f["q"]:
        escaped = f["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        cond.append("(r.title LIKE ? ESCAPE '\\' OR r.description LIKE ? ESCAPE '\\'"
                    " OR r.room LIKE ? ESCAPE '\\')")
        params += [pattern, pattern, pattern]
    if f["status"] == "open":
        cond.append("r.status <> ?")
        params.append(STATUS_RESOLVED)
    elif f["status"]:
        cond.append("r.status = ?")
        params.append(f["status"])
    for key, column in (("location", "r.location"), ("category", "r.category"),
                        ("priority", "r.priority")):
        if f[key]:
            cond.append(f"{column} = ?")
            params.append(f[key])
    if f["assignee"] == "none":
        cond.append("r.assignee_id IS NULL")
    elif f["assignee"] == "me":
        cond.append("r.assignee_id = ?")
        params.append(g.user["id"])
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY r.created_at DESC, r.id DESC"
    rows = get_db().execute(sql, params).fetchall()

    now = now_local()
    items = [{"r": r, "overdue": is_overdue(r, now), "due": due_at(r)} for r in rows]
    if f["overdue"]:
        items = [i for i in items if i["overdue"]]
    sort = f["sort"]
    if sort == "oldest":
        items.reverse()
    elif sort == "priority":
        items.sort(key=lambda i: (i["r"]["status"] == STATUS_RESOLVED,
                                  PRIORITY_RANK.get(i["r"]["priority"], 1), i["r"]["created_at"]))
    elif sort == "votes":
        items.sort(key=lambda i: -i["r"]["votes"])
    elif sort == "updated":
        items.sort(key=lambda i: i["r"]["updated_at"], reverse=True)
    return items


@bp.route("/")
@staff_required  # CF-12：只有 staff 能進來，student／未登入回 403（AC4 伺服器端）
def dashboard():
    """CF-13 AC1：staff 的管理頁，列出報修，每筆都有改狀態的表單。期末加上篩選、排序、分頁與逾期提示。"""
    f = staff_filters()
    items = filtered_reports(f)
    pages = max(1, -(-len(items) // PAGE_SIZE))
    page = min(page_arg(), pages)
    shown = items[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]

    all_rows = get_db().execute("SELECT status, priority, created_at, assignee_id FROM reports"
                                ).fetchall()
    now = now_local()
    summary = {
        "all": len(all_rows),
        "open": sum(1 for r in all_rows if r["status"] != STATUS_RESOLVED),
        "overdue": sum(1 for r in all_rows if is_overdue(r, now)),
        "unassigned": sum(1 for r in all_rows
                          if r["status"] != STATUS_RESOLVED and not r["assignee_id"]),
        "mine": sum(1 for r in all_rows
                    if r["status"] != STATUS_RESOLVED and r["assignee_id"] == g.user["id"]),
    }
    staff_users = get_db().execute("SELECT id, username FROM users WHERE role = ? AND is_active = 1"
                                   " ORDER BY username", (ROLE_STAFF,)).fetchall()
    args = {k: v for k, v in request.args.items() if k != "page"}
    return render_template(
        "staff/dashboard.html", items=shown, total=len(items), page=page, pages=pages, args=args,
        f=f, summary=summary, statuses=STATUSES, locations=LOCATIONS, categories=CATEGORIES,
        priorities=PRIORITIES, sorts=SORTS, staff_users=staff_users, sla_days=SLA_DAYS,
    )


# ---------------------------------------------------------------- 改狀態（CF-13）

@bp.route("/reports/<int:report_id>/status", methods=["POST"])
@staff_required  # AC4：就算 student 自己送出這個表單，也會在這裡被擋下（403）
def update_status(report_id):
    """CF-13：把一筆報修改成新的狀態，並儲存處理說明（resolution note）。"""
    new_status = request.form.get("status", "")
    note = request.form.get("resolution_note", "").strip()  # 只有空白也算沒填
    back = safe_next(url_for("staff.dashboard"))

    db = get_db()
    report = db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    if report is None:
        abort(404)  # 要改的報修不存在

    # 狀態只能是固定的三種（Submitted / In Progress / Resolved），防止有人亂送值
    if new_status not in STATUSES:
        flash(_(INVALID_STATUS_MESSAGE))
        return redirect(back)

    # AC2：改成 Resolved 一定要寫處理說明，否則擋下來、什麼都不改
    if new_status == STATUS_RESOLVED and not note:
        flash(_("Report #{id}: {message}", id=report_id, message=_(NOTE_REQUIRED_MESSAGE)))
        return redirect(back)

    # AC3：寫進資料庫並 commit，重新整理或重開程式後都還在
    #      note 沒填就存 NULL；updated_at 記錄這次修改的時間（CF-11 會顯示）
    becomes_resolved = new_status == STATUS_RESOLVED and report["status"] != STATUS_RESOLVED
    db.execute(
        "UPDATE reports"
        " SET status = ?, resolution_note = ?, updated_at = datetime('now', 'localtime')"
        + (", resolved_at = datetime('now', 'localtime')" if becomes_resolved else "")
        + (", resolved_at = NULL" if new_status != STATUS_RESOLVED else "")
        + " WHERE id = ?",
        (new_status, note or None, report_id),
    )
    # 處理歷程與通知：狀態真的有變才記錄；Resolved 時把處理說明一起記下
    if new_status != report["status"]:
        add_event(report_id, "status", g.user["id"], status=new_status,
                  body=note if new_status == STATUS_RESOLVED else None)
        notify(report["created_by"], report_id, "status", status=new_status,
               skip_user=g.user["id"])
    # 職員第一次處理而且還沒有負責人：自動指派給自己
    if not report["assignee_id"] and new_status != report["status"]:
        db.execute("UPDATE reports SET assignee_id = ? WHERE id = ?", (g.user["id"], report_id))
    db.commit()
    if becomes_resolved:
        notify_reporter_resolved(report, note)
    flash(_("Report #{id} updated to {status}.", id=report_id, status=_(new_status)))
    return redirect(back)


@bp.route("/reports/<int:report_id>/assignment", methods=["POST"])
@staff_required
def update_assignment(report_id):
    """設定優先級與負責職員。"""
    db = get_db()
    report = db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    if report is None:
        abort(404)
    back = safe_next(url_for("reports.detail", report_id=report_id))
    priority = request.form.get("priority", report["priority"])
    if priority not in PRIORITIES:
        flash(_("Please choose a valid priority."))
        return redirect(back)
    raw = request.form.get("assignee_id", "")
    assignee_id = None
    if raw:
        row = db.execute("SELECT id FROM users WHERE id = ? AND role = ? AND is_active = 1",
                         (int(raw) if raw.isdigit() else -1, ROLE_STAFF)).fetchone()
        if row is None:
            flash(_("Please choose a staff member from the list."))
            return redirect(back)
        assignee_id = row["id"]
    if priority != report["priority"]:
        add_event(report_id, "priority", g.user["id"], status=priority)
    if assignee_id != report["assignee_id"]:
        name = db.execute("SELECT username FROM users WHERE id = ?", (assignee_id,)).fetchone() \
            if assignee_id else None
        add_event(report_id, "assigned", g.user["id"], body=name["username"] if name else None)
        notify(assignee_id, report_id, "assigned", skip_user=g.user["id"])
    db.execute("UPDATE reports SET priority = ?, assignee_id = ?,"
               " updated_at = datetime('now', 'localtime') WHERE id = ?",
               (priority, assignee_id, report_id))
    db.commit()
    flash(_("Report #{id}: priority and assignee saved.", id=report_id))
    return redirect(back)


def notify_reporter_resolved(report, note):
    """報修改成 Resolved 時，寄信通知送出報修的人（有登入送出、而且 Email 已驗證的才寄）。"""
    if report["created_by"] is None:
        return
    user = get_db().execute(
        "SELECT username, email, email_verified FROM users WHERE id = ?", (report["created_by"],)
    ).fetchone()
    if user is None or not user["email"] or not user["email_verified"]:
        return
    link = url_for("reports.detail", report_id=report["id"], _external=True)
    send_email(
        user["email"], f"Your report #{report['id']} has been resolved",
        f"Hi {user['username']},\n\n"
        f"Your report \"{report['title']}\" (#{report['id']}) is now Resolved.\n\n"
        f"Resolution note: {note}\n\n"
        f"Was it fixed properly? Rate it or reopen it here: {link}\n",
    )


# ---------------------------------------------------------------- 統計分析

def month_keys(now, count=6):
    keys = []
    year, month = now.year, now.month
    for _i in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(keys))


@bp.route("/analytics")
@staff_required
def analytics():
    rows = get_db().execute(
        "SELECT r.*, (SELECT COUNT(*) FROM report_votes v WHERE v.report_id = r.id) AS votes"
        " FROM reports r").fetchall()
    now = now_local()
    total = len(rows)
    resolved = [r for r in rows if r["status"] == STATUS_RESOLVED]
    durations = []
    for r in resolved:
        start, end = parse_ts(r["created_at"]), parse_ts(r["resolved_at"] or r["updated_at"])
        if start and end and end >= start:
            durations.append((end - start).total_seconds() / 86400)
    ratings = [r["rating"] for r in rows if r["rating"]]
    months = month_keys(now)
    submitted_by_month = Counter(r["created_at"][:7] for r in rows)
    resolved_by_month = Counter((r["resolved_at"] or r["updated_at"])[:7] for r in resolved)
    open_rows = [r for r in rows if r["status"] != STATUS_RESOLVED]
    kpis = {
        "total": total,
        "open": len(open_rows),
        "overdue": sum(1 for r in rows if is_overdue(r, now)),
        "avg_days": round(sum(durations) / len(durations), 1) if durations else None,
        "avg_rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
        "ratings": len(ratings),
        "rate": round(len(resolved) * 100 / total) if total else 0,
        "last30": sum(1 for r in rows if (parse_ts(r["created_at"]) or now) >= now - timedelta(days=30)),
    }

    def bars(values, keys):
        counts = Counter(values)
        top = max([counts.get(k, 0) for k in keys] + [1])
        return [{"label": k, "value": counts.get(k, 0), "pct": round(counts.get(k, 0) * 100 / top)}
                for k in keys]

    trend_top = max([submitted_by_month.get(m, 0) for m in months]
                    + [resolved_by_month.get(m, 0) for m in months] + [1])
    trend = [{"month": m, "submitted": submitted_by_month.get(m, 0),
              "resolved": resolved_by_month.get(m, 0),
              "s_pct": round(submitted_by_month.get(m, 0) * 100 / trend_top),
              "r_pct": round(resolved_by_month.get(m, 0) * 100 / trend_top)} for m in months]
    top_votes = sorted([r for r in open_rows if r["votes"]], key=lambda r: -r["votes"])[:5]
    return render_template(
        "staff/analytics.html", kpis=kpis, trend=trend, top_votes=top_votes,
        by_category=bars([r["category"] for r in rows], CATEGORIES),
        by_location=bars([r["location"] for r in rows], LOCATIONS),
        open_by_priority=bars([r["priority"] for r in open_rows], PRIORITIES),
        by_status=bars([r["status"] for r in rows], STATUSES),
    )


@bp.route("/export.csv")
@staff_required
def export_csv():
    """匯出目前篩選條件下的報修（給學校內部用，Excel 打開中文不會亂碼）。"""
    f = staff_filters()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "title", "location", "room", "category", "status", "priority", "assignee",
                "votes", "overdue", "created_at", "updated_at", "resolved_at", "rating"])
    for item in filtered_reports(f):
        r = item["r"]
        w.writerow([r["id"], r["title"], r["location"], r["room"] or "", r["category"], r["status"],
                    r["priority"], r["assignee_name"] or "", r["votes"],
                    "yes" if item["overdue"] else "", r["created_at"], r["updated_at"],
                    r["resolved_at"] or "", r["rating"] or ""])
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=campusfix-reports.csv"})


# ---------------------------------------------------------------- QR Code 報修

def qr_svg(url):
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    svg = img.to_string(encoding="unicode")
    return Markup(svg[svg.index("<svg"):])  # 去掉 XML 宣告，直接嵌進頁面


@bp.route("/qr")
@staff_required
def qr_codes():
    """產生可以列印、貼在教室或設備上的 QR Code；掃描後打開已經填好地點的報修表單。"""
    location = request.args.get("location", "").strip()
    rooms_raw = request.args.get("rooms", "")
    rooms = [r.strip()[:60] for r in rooms_raw.replace("\r", "").split("\n") if r.strip()][:40]
    targets = []
    chosen = [location] if location in LOCATIONS else LOCATIONS
    for loc in chosen:
        for room in (rooms or [""]):
            url = url_for("reports.new_report", location=loc, room=room or None, _external=True)
            targets.append({"location": loc, "room": room, "url": url, "svg": qr_svg(url)})
    return render_template("staff/qr.html", targets=targets, locations=LOCATIONS,
                           location=location if location in LOCATIONS else "", rooms=rooms_raw)


# ---------------------------------------------------------------- 管理者：帳號管理

@bp.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    db = get_db()
    errors, form = {}, {}
    if request.method == "POST":
        form = request.form
        username = form.get("username", "").strip()
        email = form.get("email", "").strip().lower()
        password = form.get("password", "")
        if not USERNAME_RE.match(username):
            errors["username"] = _("Username must be 3-30 characters: letters, numbers, . _ -")
        elif db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            errors["username"] = _("This username is already taken")
        if email and not EMAIL_RE.match(email):
            errors["email"] = _("Please enter a valid email address")
        elif email and db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
            errors["email"] = _("An account with this email already exists")
        if len(password) < MIN_PASSWORD:
            errors["password"] = _("Password must be at least {n} characters", n=MIN_PASSWORD)
        if not errors:
            db.execute("INSERT INTO users (username, password_hash, role, email, email_verified)"
                       " VALUES (?, ?, ?, ?, 1)",
                       (username, generate_password_hash(password), ROLE_STAFF, email or None))
            db.commit()
            flash(_("Staff account {name} created.", name=username))
            return redirect(url_for("staff.users"))
    q = request.args.get("q", "").strip()
    sql = ("SELECT id, username, email, role, is_admin, is_active, email_verified,"
           " (SELECT COUNT(*) FROM reports r WHERE r.created_by = users.id) AS reports"
           " FROM users")
    params = []
    if q:
        sql += " WHERE username LIKE ? OR email LIKE ?"
        params = [f"%{q}%", f"%{q}%"]
    rows = db.execute(sql + " ORDER BY role DESC, username", params).fetchall()
    from .mail import mail_configured
    return render_template("staff/users.html", users=rows, form=form, errors=errors, q=q,
                           mail_ready=mail_configured(),
                           mail_user=current_app.config.get("MAIL_USERNAME", ""),
                           cron_ready=bool(current_app.config.get("CRON_SECRET")))


@bp.route("/users/<int:user_id>", methods=["POST"])
@admin_required
def update_user(user_id):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        abort(404)
    if user_id == g.user["id"]:
        flash(_("You cannot change your own account here."))
        return redirect(url_for("staff.users"))
    action = request.form.get("action", "")
    if action == "make_staff":
        db.execute("UPDATE users SET role = ? WHERE id = ?", (ROLE_STAFF, user_id))
    elif action == "make_student":
        db.execute("UPDATE users SET role = ?, is_admin = 0 WHERE id = ?", (ROLE_STUDENT, user_id))
        db.execute("UPDATE reports SET assignee_id = NULL WHERE assignee_id = ?", (user_id,))
    elif action == "toggle_admin" and user["role"] == ROLE_STAFF:
        db.execute("UPDATE users SET is_admin = ? WHERE id = ?",
                   (0 if user["is_admin"] else 1, user_id))
    elif action == "toggle_active":
        db.execute("UPDATE users SET is_active = ? WHERE id = ?",
                   (0 if user["is_active"] else 1, user_id))
    else:
        abort(400)
    db.commit()
    flash(_("Account {name} updated.", name=user["username"]))
    return redirect(url_for("staff.users"))


@bp.route("/users/test-email", methods=["POST"])
@admin_required
def test_email():
    """管理者寄一封測試信，確認 Vercel 上的 Gmail 設定是否正確。"""
    from .mail import last_error, mail_configured
    to = request.form.get("to", "").strip()
    if not EMAIL_RE.match(to):
        flash(_("Please enter a valid email address"))
    elif not mail_configured():
        flash(_("Email is not set up yet: add MAIL_SERVER, MAIL_USERNAME and MAIL_PASSWORD in Vercel, then redeploy."))
    elif send_email(to, "CampusFix test email",
                    "This is a test email from CampusFix.\n\nIf you can read this, email is set up correctly.\n"):
        flash(_("Test email sent to {email}. Check the inbox (and the spam folder).", email=to))
    elif last_error() == "auth":
        flash(_("Gmail rejected the login. Check MAIL_USERNAME and that MAIL_PASSWORD is a 16-character app password, not your normal password."))
    else:
        flash(_("Sending failed ({reason}). Check MAIL_SERVER and MAIL_PORT.", reason=last_error() or "unknown"))
    return redirect(url_for("staff.users") + "#mail-test")


# ---------------------------------------------------------------- 逾期提醒（Vercel Cron 每天呼叫）

cron_bp = Blueprint("tasks", __name__, url_prefix="/tasks")


@cron_bp.route("/sla-reminder")
def sla_reminder():
    """每天早上把逾期未結案的報修通知負責職員（站內通知 + 有 Email 的寄信）。

    Vercel Cron 會帶 Authorization: Bearer <CRON_SECRET>；沒設定 CRON_SECRET 時這個網址不開放。
    """
    secret = current_app.config.get("CRON_SECRET") or os.environ.get("CRON_SECRET", "")
    sent = request.headers.get("Authorization", "")
    if not secret or not hmac.compare_digest(sent, f"Bearer {secret}"):
        abort(404)
    db = get_db()
    now = now_local()
    rows = db.execute("SELECT * FROM reports WHERE status <> ?", (STATUS_RESOLVED,)).fetchall()
    overdue = [r for r in rows if is_overdue(r, now)]
    by_user = {}
    for r in overdue:
        for uid in ([r["assignee_id"]] if r["assignee_id"] else staff_ids()):
            by_user.setdefault(uid, []).append(r)
            notify(uid, r["id"], "overdue")
    db.commit()
    emails = 0
    for uid, reports in by_user.items():
        user = db.execute("SELECT username, email FROM users WHERE id = ?", (uid,)).fetchone()
        if user and user["email"]:
            lines = "\n".join(f"- #{r['id']} {r['title']} ({r['priority']}, {r['location']}): "
                              f"{url_for('reports.detail', report_id=r['id'], _external=True)}"
                              for r in reports)
            send_email(user["email"], f"CampusFix: {len(reports)} overdue report(s)",
                       f"Hi {user['username']},\n\nThese reports are past their deadline:\n\n{lines}\n")
            emails += 1
    return {"overdue": len(overdue), "emails": emails}
