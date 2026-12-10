"""學生端：送出報修、列表、詳細頁、搜尋（CF-4～CF-11），以及期末加的照片與「我的報修」。"""
from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from .auth import login_required
from .constants import CATEGORIES, LOCATIONS, STATUS_IN_PROGRESS, STATUS_RESOLVED, STATUS_SUBMITTED
from .db import get_db

bp = Blueprint("reports", __name__, url_prefix="/reports")


def search_reports(keyword="", location=""):
    """CF-9、CF-10 的搜尋規則（CF-6 抽成共用函式，列表頁和報修表單都用這一個）。

    - keyword：比對 title 或 description，不分大小寫；空字串代表不篩選（CF-9）
    - location：地點完全相同才符合；空字串代表 All locations（CF-10）
    - 兩個條件同時使用時取 AND（CF-10 AC2）
    呼叫前請先 strip()。回傳依送出時間由新到舊排序的報修（CF-7）。
    """
    sql = "SELECT id, title, location, category, status, created_at, updated_at FROM reports"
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
        errors["location"] = "Please choose a location from the list"
    if category and category not in CATEGORIES:
        errors["category"] = "Please choose a category from the list"
    return errors


REPORT_FIELDS = ("title", "location", "category", "description")

# 照片：最多 3 張、每張 3 MB。瀏覽器送出前會先縮小成約 1600px 的 JPEG（new.html），通常只有幾百 KB。
MAX_PHOTOS = 3
MAX_PHOTO_BYTES = 3 * 1024 * 1024
PHOTO_TOO_MANY = f"You can attach up to {MAX_PHOTOS} photos"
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
        return [], PHOTO_TOO_MANY
    photos = []
    for f in chosen:
        data = f.read(MAX_PHOTO_BYTES + 1)
        if len(data) > MAX_PHOTO_BYTES:
            return [], PHOTO_TOO_LARGE
        mime = detect_image_type(data)
        if mime is None:
            return [], PHOTO_BAD_TYPE
        photos.append((mime, data))
    return photos, None


def validate_report(data):
    """CF-4 + CF-5 的完整檢查，送出報修表單使用。

    回傳 (clean, errors)：clean 是 strip() 後的四個欄位，errors 是 {欄位: 訊息}。
    """
    clean = {}
    errors = {}
    for field in REPORT_FIELDS:
        value = data.get(field, "")
        clean[field] = value.strip() if isinstance(value, str) else ""
        # CF-4：每個空白的欄位都給一個「指出是哪個欄位」的錯誤訊息
        if not clean[field]:
            errors[field] = f"{field.capitalize()} is required"
    # CF-5：location 和 category 必須在固定清單內（用 strip() 後的值檢查，和存進資料庫的值一致）
    errors.update(validate_choices(clean))
    return clean, errors


@bp.route("/new", methods=["GET", "POST"])
def new_report():
    errors = {}
    form = {}
    if request.method == "POST":
        form = request.form
        clean, errors = validate_report(form)
        title, location = clean["title"], clean["location"]
        category, description = clean["category"], clean["description"]
        photos, photo_error = read_photos(request.files.getlist("photos"))
        if photo_error:
            errors["photos"] = photo_error

        # CF-4：沒有任何錯誤才寫進資料庫；有錯就往下走，重新顯示表單和錯誤訊息
        if not errors:
            db = get_db()
            cursor = db.execute(
                "INSERT INTO reports (title, location, category, description, created_by)"
                " VALUES (?, ?, ?, ?, ?)",
                (title, location, category, description,
                 g.user["id"] if g.user else None),
            )
            report_id = cursor.lastrowid  # 資料庫自動產生的唯一 ID
            for mime, data in photos:
                db.execute("INSERT INTO report_photos (report_id, mime, data) VALUES (?, ?, ?)",
                           (report_id, mime, data))
            db.commit()  # 報修和照片一起寫進資料庫，重新整理或重開程式後資料仍在
            flash(f"Report #{report_id} submitted. Status: {STATUS_SUBMITTED}")
            return redirect(url_for("reports.detail", report_id=report_id))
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


@bp.route("/")
def list_reports():
    keyword = request.args.get("q", "").strip()
    # CF-10：下拉選單的 "All locations" 送出的是空字串 ""，代表不篩選地點（AC3）
    location = request.args.get("location", "").strip()
    # CF-7: 每次請求都直接查資料庫，所以新送出的報修不用重開程式就會出現。
    # CF-9、CF-10 的搜尋規則已由 CF-6 抽成 search_reports()（行為不變）
    reports = search_reports(keyword, location)
    return render_template(
        "reports/list.html", reports=reports,
        keyword=keyword, location=location, locations=LOCATIONS, stats=report_stats(),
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
        "SELECT id, title, location, category, status, resolution_note, created_at, updated_at"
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
        flash("Please enter a report ID")
        return redirect(url_for("reports.list_reports"))
    if not report_id.isascii() or not report_id.isdigit():
        return report_not_found(raw_id)
    return redirect(url_for("reports.detail", report_id=int(report_id)))


# SQLite INTEGER 的最大值；超過這個數字的 ID 不可能存在，直接當作找不到，
# 避免 sqlite3 綁定參數時 OverflowError 變成 500。
MAX_REPORT_ID = 2**63 - 1


@bp.route("/<int:report_id>")
def detail(report_id):
    """CF-8：顯示單筆報修的所有欄位與目前狀態（AC1、AC4）。

    CF-11：另外顯示最後更新時間；Resolved 的報修再顯示處理說明。
    """
    report = None
    if report_id <= MAX_REPORT_ID:
        report = get_db().execute(
            "SELECT * FROM reports WHERE id = ?", (report_id,)
        ).fetchone()
    if report is None:
        return report_not_found(report_id)
    # CF-11 AC1、AC3：只有「狀態是 Resolved 而且真的有處理說明」才顯示處理說明區塊，
    # 其他狀態（Submitted、In Progress）不會出現空白的處理說明欄位。
    # In Progress 就算有說明也不顯示（PO 授權的設計決定）：Resolved 改回 In Progress 時，
    # CF-13 的表單會沿用舊的說明，若照樣顯示，學生會看到「已修好」的過期說明。
    show_resolution = report["status"] == STATUS_RESOLVED and bool(report["resolution_note"])
    photo_ids = [row["id"] for row in get_db().execute(
        "SELECT id FROM report_photos WHERE report_id = ? ORDER BY id", (report_id,))]
    is_mine = bool(g.user and report["created_by"] == g.user["id"])
    return render_template("reports/detail.html", report=report,
                           show_resolution=show_resolution, photo_ids=photo_ids, is_mine=is_mine)


@bp.route("/<int:report_id>/photos/<int:photo_id>")
def photo(report_id, photo_id):
    """回傳照片本身。照片和報修一樣是公開的，網址要同時對上報修 ID 和照片 ID。"""
    if report_id > MAX_REPORT_ID or photo_id > MAX_REPORT_ID:
        abort(404)
    row = get_db().execute(
        "SELECT mime, data FROM report_photos WHERE id = ? AND report_id = ?",
        (photo_id, report_id),
    ).fetchone()
    if row is None:
        abort(404)
    resp = Response(bytes(row["data"]), mimetype=row["mime"])  # Postgres 回傳 memoryview，轉成 bytes
    resp.headers["Cache-Control"] = "public, max-age=86400, immutable"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@bp.route("/<path:raw_id>")
def detail_invalid_id(raw_id):
    """CF-8：/reports/abc、/reports/-1 這類不是正整數的 ID，也顯示 Report not found（AC3）。"""
    return report_not_found(raw_id)


def report_not_found(report_id):
    """CF-8 AC3：有導覽列、清楚的 "Report not found" 頁面，回傳 404。"""
    return render_template("reports/not_found.html", report_id=report_id), 404
