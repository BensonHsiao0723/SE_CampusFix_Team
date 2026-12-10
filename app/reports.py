"""學生端：送出、列表、詳細頁、搜尋（CF-4～CF-11），以及期末加的功能：
照片、我的報修、處理歷程與留言、我也遇到（+1）、評分與重新開啟、編輯與撤回、匿名、樓層教室。"""
from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from .activity import PRIORITIES, add_event, is_overdue, load_events, notify, notify_handlers
from .auth import login_required
from .constants import (CATEGORIES, LOCATIONS, ROLE_STAFF, STATUS_IN_PROGRESS, STATUS_RESOLVED,
                        STATUS_SUBMITTED, STATUSES)
from .db import get_db
from .i18n import gettext as _

bp = Blueprint("reports", __name__, url_prefix="/reports")

PAGE_SIZE = 20
MAX_ROOM = 60
MAX_COMMENT = 2000

# 列表用的欄位；votes 是「我也遇到」的人數
LIST_COLUMNS = ("id, title, location, room, category, status, priority, created_at, updated_at,"
                " (SELECT COUNT(*) FROM report_votes v WHERE v.report_id = reports.id) AS votes")


def search_reports(keyword="", location="", status=""):
    """CF-9、CF-10 的搜尋規則（CF-6 抽成共用函式，列表頁和報修表單都用這一個）。

    - keyword：比對 title 或 description，不分大小寫；空字串代表不篩選（CF-9）
    - location：地點完全相同才符合；空字串代表 All locations（CF-10）
    - status：狀態完全相同才符合；空字串代表全部狀態（期末新增）
    - 多個條件同時使用時取 AND（CF-10 AC2）
    呼叫前請先 strip()。回傳依送出時間由新到舊排序的報修（CF-7）。
    """
    sql = f"SELECT {LIST_COLUMNS} FROM reports"
    params = []
    # CF-10：每個篩選條件各放一個，最後用 AND 接起來，
    #        所以 keyword 和 location 同時使用時，兩個條件都要符合（AC2）
    conditions = []

    # CF-9：有輸入關鍵字才加條件；keyword 已經 strip() 過，只有空白就等於沒輸入，顯示全部（AC3）
    if keyword:
        # % 和 _ 在 LIKE 裡是萬用字元，先在前面加 \ 讓它們變成一般文字，
        # 這樣搜尋 "100%" 只會找到真的含有 "100%" 的報修，而不是全部
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"  # 前後加 %：只要「包含」關鍵字就算符合
        # LIKE 對英文字母不分大小寫，所以 wifi / WiFi / WIFI 結果相同（AC2）
        # title 或 description 任一個包含關鍵字就符合（AC1）
        conditions.append("(title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')")
        params += [pattern, pattern]

    # CF-10：有選地點才加條件；地點要完全相同才算符合（AC1）
    if location:
        conditions.append("location = ?")
        params.append(location)

    if status:
        conditions.append("status = ?")
        params.append(status)

    # CF-10：有任何條件才加 WHERE；兩個條件都有時變成 "... WHERE (關鍵字) AND location = ?"
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)

    # CF-7：最新的排最前面；created_at 只精確到秒，同一秒內再用 id 由大到小排
    sql += " ORDER BY created_at DESC, id DESC"
    # 用 ? 代入使用者輸入，不直接拼進 SQL 字串，避免 SQL injection
    return get_db().execute(sql, params).fetchall()


def validate_choices(form):
    """CF-5：檢查 location 和 category 是否在固定清單內。

    回傳錯誤訊息的 dict，例如 {"location": "..."}；全部正確時回傳空 dict。
    空白的值不在這裡處理，留給 CF-4 的必填檢查，避免同一個欄位出現兩個錯誤訊息。
    """
    errors = {}
    location = form.get("location", "")
    category = form.get("category", "")
    if location and location not in LOCATIONS:
        errors["location"] = _("Please choose a location from the list")
    if category and category not in CATEGORIES:
        errors["category"] = _("Please choose a category from the list")
    return errors


REPORT_FIELDS = ("title", "location", "category", "description")
REQUIRED_MESSAGES = {
    "title": "Title is required",
    "location": "Location is required",
    "category": "Category is required",
    "description": "Description is required",
}


def validate_report(data):
    """CF-4 + CF-5 的完整檢查，送出與編輯報修都用這一個。

    回傳 (clean, errors)：clean 是 strip() 後的欄位（含選填的 room），errors 是 {欄位: 訊息}。
    """
    clean = {}
    errors = {}
    for field in REPORT_FIELDS:
        value = data.get(field, "")
        clean[field] = value.strip() if isinstance(value, str) else ""
        # CF-4：每個空白的欄位都給一個「指出是哪個欄位」的錯誤訊息
        if not clean[field]:
            errors[field] = _(REQUIRED_MESSAGES[field])
    # CF-5：location 和 category 必須在固定清單內（用 strip() 後的值檢查，和存進資料庫的值一致）
    errors.update(validate_choices(clean))
    room = data.get("room", "")
    clean["room"] = room.strip() if isinstance(room, str) else ""
    if len(clean["room"]) > MAX_ROOM:
        errors["room"] = _("Floor / room must be {n} characters or fewer", n=MAX_ROOM)
    return clean, errors


# ---------------------------------------------------------------- 照片

# 照片：最多 3 張、每張 3 MB。瀏覽器送出前會先縮小成約 1600px 的 JPEG（photo_picker.js），通常只有幾百 KB。
MAX_PHOTOS = 3
MAX_PHOTO_BYTES = 3 * 1024 * 1024
PHOTO_TOO_MANY = "You can attach up to 3 photos"
PHOTO_TOO_LARGE = "Each photo must be 3 MB or smaller"
PHOTO_BAD_TYPE = "Photos must be JPEG, PNG, GIF or WebP images"


def detect_image_type(data):
    """看檔案開頭的位元組判斷圖片格式，不相信瀏覽器送來的檔名或 Content-Type。"""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def read_photos(files):
    """回傳 ([(mime, bytes), ...], 錯誤訊息或 None)。沒選照片時回傳空清單。"""
    chosen = [f for f in files if f and f.filename]
    if len(chosen) > MAX_PHOTOS:
        return [], _(PHOTO_TOO_MANY)
    photos = []
    for f in chosen:
        data = f.read(MAX_PHOTO_BYTES + 1)
        if len(data) > MAX_PHOTO_BYTES:
            return [], _(PHOTO_TOO_LARGE)
        mime = detect_image_type(data)
        if mime is None:
            return [], _(PHOTO_BAD_TYPE)
        photos.append((mime, data))
    return photos, None


def save_photos(db, report_id, photos, event_id=None):
    for mime, data in photos:
        db.execute("INSERT INTO report_photos (report_id, event_id, mime, data) VALUES (?, ?, ?, ?)",
                   (report_id, event_id, mime, data))


# ---------------------------------------------------------------- 送出報修

@bp.route("/new", methods=["GET", "POST"])
def new_report():
    errors = {}
    form = {}
    if request.method == "POST":
        form = request.form
        clean, errors = validate_report(form)
        photos, photo_error = read_photos(request.files.getlist("photos"))
        if photo_error:
            errors["photos"] = photo_error

        # CF-4：沒有任何錯誤才寫進資料庫；有錯就往下走，重新顯示表單和錯誤訊息
        if not errors:
            db = get_db()
            anonymous = 1 if (g.user and form.get("anonymous")) else 0
            cursor = db.execute(
                "INSERT INTO reports (title, location, room, category, description, created_by,"
                " anonymous) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (clean["title"], clean["location"], clean["room"] or None, clean["category"],
                 clean["description"], g.user["id"] if g.user else None, anonymous),
            )
            report_id = cursor.lastrowid  # 資料庫自動產生的唯一 ID
            save_photos(db, report_id, photos)
            report = {"id": report_id, "assignee_id": None}
            notify_handlers(report, "new")
            db.commit()  # 報修和照片一起寫進資料庫，重新整理或重開程式後資料仍在
            flash(_("Report #{id} submitted. Status: {status}", id=report_id,
                    status=_(STATUS_SUBMITTED)))
            return redirect(url_for("reports.detail", report_id=report_id))
    else:
        # QR Code 報修：網址帶 ?location=Library&room=3F 時，先把地點填好
        loc = request.args.get("location", "").strip()
        form = {"location": loc if loc in LOCATIONS else "",
                "room": request.args.get("room", "").strip()[:MAX_ROOM]}
    # CF-6：表單上方的「送出前先查查看」面板。用 check_q / check_location 當參數名稱，
    #       避免和下面報修表單的 location 欄位混在一起。
    check_q = request.args.get("check_q", "").strip()
    check_location = request.args.get("check_location", "").strip()
    checked = "check_q" in request.args or "check_location" in request.args
    # AC4：和列表頁用同一個 search_reports()，規則完全相同
    similar = search_reports(check_q, check_location) if checked else []
    return render_template(
        "reports/new.html", form=form, errors=errors,
        locations=LOCATIONS, categories=CATEGORIES,
        check_q=check_q, check_location=check_location,
        checked=checked, similar=similar,
    )


# ---------------------------------------------------------------- 列表與統計

def paginate(rows, page):
    pages = max(1, -(-len(rows) // PAGE_SIZE))
    page = min(max(page, 1), pages)
    start = (page - 1) * PAGE_SIZE
    return rows[start:start + PAGE_SIZE], page, pages


def page_arg():
    raw = request.args.get("page", "1")
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 6 else 1


@bp.route("/")
def list_reports():
    keyword = request.args.get("q", "").strip()
    # CF-10：下拉選單的 "All locations" 送出的是空字串 ""，代表不篩選地點（AC3）
    location = request.args.get("location", "").strip()
    status = request.args.get("status", "").strip()
    if status not in STATUSES:
        status = ""
    # CF-7: 每次請求都直接查資料庫，所以新送出的報修不用重開程式就會出現。
    # CF-9、CF-10 的搜尋規則已由 CF-6 抽成 search_reports()（行為不變）
    rows = search_reports(keyword, location, status)
    reports, page, pages = paginate(rows, page_arg())
    return render_template(
        "reports/list.html", reports=reports, total=len(rows), page=page, pages=pages,
        keyword=keyword, location=location, status=status,
        locations=LOCATIONS, statuses=STATUSES, stats=report_stats(),
    )


def report_stats(user_id=None):
    """列表頁上方的統計卡片（全部、未結案、處理中、結案率）。給 user_id 時只算那個人的報修。"""
    sql = "SELECT status, COUNT(*) FROM reports"
    params = ()
    if user_id is not None:
        sql += " WHERE created_by = ?"
        params = (user_id,)
    counts = {row[0]: row[1] for row in get_db().execute(sql + " GROUP BY status", params)}
    total = sum(counts.values())
    resolved = counts.get(STATUS_RESOLVED, 0)
    return {
        "total": total,
        "open": total - resolved,
        "in_progress": counts.get(STATUS_IN_PROGRESS, 0),
        "resolved": resolved,
        "rate": round(resolved * 100 / total) if total else 0,
    }


@bp.route("/mine")
@login_required
def my_reports():
    """登入後看自己送出的報修，以及是否已經結案（Resolved）和處理說明。"""
    reports = get_db().execute(
        "SELECT id, title, location, room, category, status, resolution_note, rating, created_at,"
        " updated_at, (SELECT COUNT(*) FROM report_events e WHERE e.report_id = reports.id"
        " AND e.kind = 'comment' AND e.internal = 0) AS comments"
        " FROM reports WHERE created_by = ? ORDER BY created_at DESC, id DESC",
        (g.user["id"],),
    ).fetchall()
    return render_template("reports/mine.html", reports=reports, stats=report_stats(g.user["id"]))


@bp.route("/lookup")
def lookup():
    """CF-8：依使用者輸入的 ID 跳到詳細頁（AC2）。

    列表上的 ID 顯示成 "#12"，所以輸入時也接受前面帶 "#"。
    """
    raw_id = request.args.get("id", "").strip()
    report_id = raw_id.removeprefix("#").strip()
    if not report_id:
        flash(_("Please enter a report ID"))
        return redirect(url_for("reports.list_reports"))
    if not report_id.isascii() or not report_id.isdigit():
        return report_not_found(raw_id)
    return redirect(url_for("reports.detail", report_id=int(report_id)))


# SQLite INTEGER 的最大值；超過這個數字的 ID 不可能存在，直接當作找不到，
# 避免 sqlite3 綁定參數時 OverflowError 變成 500。
MAX_REPORT_ID = 2**63 - 1


def get_report(report_id):
    if report_id > MAX_REPORT_ID:
        return None
    return get_db().execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()


def is_staff():
    return bool(g.user and g.user["role"] == ROLE_STAFF)


def is_owner(report):
    return bool(g.user and report["created_by"] == g.user["id"])


# ---------------------------------------------------------------- 詳細頁

@bp.route("/<int:report_id>")
def detail(report_id):
    """CF-8：顯示單筆報修的所有欄位與目前狀態（AC1、AC4）。

    CF-11：另外顯示最後更新時間；Resolved 的報修再顯示處理說明。
    期末：照片、處理歷程時間軸、留言、+1、評分／重新開啟，以及職員的處理面板。
    """
    report = get_report(report_id)
    if report is None:
        return report_not_found(report_id)
    db = get_db()
    # CF-11 AC1、AC3：只有「狀態是 Resolved 而且真的有處理說明」才顯示處理說明區塊，
    # 其他狀態（Submitted、In Progress）不會出現空白的處理說明欄位。
    # In Progress 就算有說明也不顯示（PO 授權的設計決定）：Resolved 改回 In Progress 時，
    # CF-13 的表單會沿用舊的說明，若照樣顯示，學生會看到「已修好」的過期說明。
    show_resolution = report["status"] == STATUS_RESOLVED and bool(report["resolution_note"])
    photos = db.execute("SELECT id, event_id FROM report_photos WHERE report_id = ? ORDER BY id",
                        (report_id,)).fetchall()
    report_photo_ids = [p["id"] for p in photos if p["event_id"] is None]
    event_photos = {}
    for p in photos:
        if p["event_id"] is not None:
            event_photos.setdefault(p["event_id"], []).append(p["id"])
    staff = is_staff()
    mine = is_owner(report)
    events = load_events(report_id, include_internal=staff)
    votes = db.execute("SELECT COUNT(*) FROM report_votes WHERE report_id = ?",
                       (report_id,)).fetchone()[0]
    voted = bool(g.user) and db.execute(
        "SELECT 1 FROM report_votes WHERE report_id = ? AND user_id = ?",
        (report_id, g.user["id"])).fetchone() is not None
    reporter = assignee = None
    staff_users = []
    if staff:
        if report["created_by"] and not report["anonymous"]:
            reporter = db.execute("SELECT username, email FROM users WHERE id = ?",
                                  (report["created_by"],)).fetchone()
        staff_users = db.execute("SELECT id, username FROM users WHERE role = ? AND is_active = 1"
                                 " ORDER BY username", (ROLE_STAFF,)).fetchall()
    if report["assignee_id"]:
        assignee = db.execute("SELECT username FROM users WHERE id = ?",
                              (report["assignee_id"],)).fetchone()
    return render_template(
        "reports/detail.html", report=report, show_resolution=show_resolution,
        photo_ids=report_photo_ids, event_photos=event_photos, events=events,
        is_mine=mine, is_staff=staff, can_comment=mine or staff,
        votes=votes, voted=voted, reporter=reporter, assignee=assignee,
        staff_users=staff_users, statuses=STATUSES, priorities=PRIORITIES,
        overdue=is_overdue(report),
    )


@bp.route("/<int:report_id>/photos/<int:photo_id>")
def photo(report_id, photo_id):
    """回傳照片本身。照片和報修一樣是公開的，網址要同時對上報修 ID 和照片 ID。"""
    if report_id > MAX_REPORT_ID or photo_id > MAX_REPORT_ID:
        abort(404)
    row = get_db().execute(
        "SELECT p.mime, p.data, e.internal FROM report_photos p"
        " LEFT JOIN report_events e ON e.id = p.event_id WHERE p.id = ? AND p.report_id = ?",
        (photo_id, report_id),
    ).fetchone()
    # 內部備註附的照片只有職員看得到
    if row is None or (row["internal"] and not is_staff()):
        abort(404)
    resp = Response(bytes(row["data"]), mimetype=row["mime"])  # Postgres 回傳 memoryview，轉成 bytes
    resp.headers["Cache-Control"] = "private, max-age=86400" if row["internal"] else \
        "public, max-age=86400, immutable"
    return resp


# ---------------------------------------------------------------- 留言（含職員內部備註）

@bp.route("/<int:report_id>/comments", methods=["POST"])
@login_required
def add_comment(report_id):
    report = get_report(report_id) or abort(404)
    staff = is_staff()
    if not (staff or is_owner(report)):
        abort(403)
    body = request.form.get("body", "").strip()
    internal = staff and bool(request.form.get("internal"))
    photos, photo_error = read_photos(request.files.getlist("photos"))
    if photo_error or not body or len(body) > MAX_COMMENT:
        flash(photo_error or (_("Please write a message") if not body else
                              _("Messages must be {n} characters or fewer", n=MAX_COMMENT)))
        return redirect(url_for("reports.detail", report_id=report_id) + "#comment-form")
    db = get_db()
    event_id = add_event(report_id, "comment", g.user["id"], body=body, internal=internal)
    save_photos(db, report_id, photos, event_id)
    if staff and not internal:
        notify(report["created_by"], report_id, "comment", skip_user=g.user["id"])
    elif not staff:
        notify_handlers(report, "comment", skip_user=g.user["id"])
    db.execute("UPDATE reports SET updated_at = datetime('now', 'localtime') WHERE id = ?",
               (report_id,))
    db.commit()
    flash(_("Internal note added.") if internal else _("Message sent."))
    return redirect(url_for("reports.detail", report_id=report_id) + "#timeline")


# ---------------------------------------------------------------- 我也遇到（+1）

@bp.route("/<int:report_id>/vote", methods=["POST"])
@login_required
def vote(report_id):
    report = get_report(report_id) or abort(404)
    db = get_db()
    if is_owner(report):
        flash(_("This is your own report."))
    elif db.execute("SELECT 1 FROM report_votes WHERE report_id = ? AND user_id = ?",
                    (report_id, g.user["id"])).fetchone():
        db.execute("DELETE FROM report_votes WHERE report_id = ? AND user_id = ?",
                   (report_id, g.user["id"]))
        db.commit()
        flash(_("Removed your +1."))
    else:
        db.execute("INSERT INTO report_votes (report_id, user_id) VALUES (?, ?)",
                   (report_id, g.user["id"]))
        db.commit()
        flash(_("Thanks! Staff can see that this problem affects you too."))
    return redirect(url_for("reports.detail", report_id=report_id))


# ---------------------------------------------------------------- 評分、重新開啟

@bp.route("/<int:report_id>/rate", methods=["POST"])
@login_required
def rate(report_id):
    report = get_report(report_id) or abort(404)
    if not is_owner(report) or report["status"] != STATUS_RESOLVED:
        abort(403)
    raw = request.form.get("rating", "")
    if raw not in ("1", "2", "3", "4", "5"):
        flash(_("Please choose 1 to 5 stars."))
        return redirect(url_for("reports.detail", report_id=report_id) + "#feedback")
    comment = request.form.get("rating_comment", "").strip()[:500]
    db = get_db()
    db.execute("UPDATE reports SET rating = ?, rating_comment = ? WHERE id = ?",
               (int(raw), comment or None, report_id))
    add_event(report_id, "rating", g.user["id"], status=raw, body=comment or None)
    notify_handlers(report, "rated", skip_user=g.user["id"])
    db.commit()
    flash(_("Thank you for your feedback!"))
    return redirect(url_for("reports.detail", report_id=report_id))


@bp.route("/<int:report_id>/reopen", methods=["POST"])
@login_required
def reopen(report_id):
    report = get_report(report_id) or abort(404)
    if not is_owner(report) or report["status"] != STATUS_RESOLVED:
        abort(403)
    reason = request.form.get("reason", "").strip()[:MAX_COMMENT]
    if not reason:
        flash(_("Please tell staff what is still wrong."))
        return redirect(url_for("reports.detail", report_id=report_id) + "#feedback")
    db = get_db()
    db.execute("UPDATE reports SET status = ?, rating = NULL, rating_comment = NULL,"
               " resolved_at = NULL, updated_at = datetime('now', 'localtime') WHERE id = ?",
               (STATUS_SUBMITTED, report_id))
    add_event(report_id, "reopened", g.user["id"], status=STATUS_SUBMITTED, body=reason)
    notify_handlers(report, "reopened", skip_user=g.user["id"])
    db.commit()
    flash(_("Report reopened. Staff will look at it again."))
    return redirect(url_for("reports.detail", report_id=report_id))


# ---------------------------------------------------------------- 編輯、撤回（只有還沒開始處理時）

def editable_report(report_id):
    report = get_report(report_id) or abort(404)
    if not is_owner(report):
        abort(403)
    return report


@bp.route("/<int:report_id>/edit", methods=["GET", "POST"])
@login_required
def edit_report(report_id):
    report = editable_report(report_id)
    if report["status"] != STATUS_SUBMITTED:
        flash(_("Only reports that are still Submitted can be edited."))
        return redirect(url_for("reports.detail", report_id=report_id))
    errors = {}
    form = dict(report)
    if request.method == "POST":
        form = request.form
        clean, errors = validate_report(form)
        if not errors:
            db = get_db()
            db.execute(
                "UPDATE reports SET title = ?, location = ?, room = ?, category = ?, description = ?,"
                " updated_at = datetime('now', 'localtime') WHERE id = ?",
                (clean["title"], clean["location"], clean["room"] or None, clean["category"],
                 clean["description"], report_id))
            add_event(report_id, "edited", g.user["id"])
            db.commit()
            flash(_("Report updated."))
            return redirect(url_for("reports.detail", report_id=report_id))
    return render_template("reports/edit.html", report=report, form=form, errors=errors,
                           locations=LOCATIONS, categories=CATEGORIES)


@bp.route("/<int:report_id>/withdraw", methods=["POST"])
@login_required
def withdraw(report_id):
    report = editable_report(report_id)
    if report["status"] != STATUS_SUBMITTED:
        flash(_("Only reports that are still Submitted can be withdrawn."))
        return redirect(url_for("reports.detail", report_id=report_id))
    db = get_db()
    for table in ("notifications", "report_votes", "report_photos", "report_events"):
        db.execute(f"DELETE FROM {table} WHERE report_id = ?", (report_id,))
    db.execute("DELETE FROM reports WHERE id = ?", (report_id,))
    db.commit()
    flash(_("Report #{id} was withdrawn.", id=report_id))
    return redirect(url_for("reports.my_reports"))


# ---------------------------------------------------------------- 找不到

@bp.route("/<path:raw_id>")
def detail_invalid_id(raw_id):
    """CF-8：/reports/abc、/reports/-1 這類不是正整數的 ID，也顯示 Report not found（AC3）。"""
    return report_not_found(raw_id)


def report_not_found(report_id):
    """CF-8 AC3：有導覽列、清楚的 "Report not found" 頁面，回傳 404。"""
    return render_template("reports/not_found.html", report_id=report_id), 404
