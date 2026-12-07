"""CampusFix 對外 REST API（期末專題）。

讓外部網站、App 或課堂上的 API 工具（Postman / curl / Colab）用 JSON 讀取報修資料。

- 讀取（GET）：公開，不需登入，並開放 CORS，任何網域的網頁都能用 fetch() 取用
- 寫入（POST / PATCH）：需要在 header 帶 X-API-Key（金鑰由環境變數 API_KEYS 設定）
- 每個 IP 每分鐘有請求上限，超過回 429（對應課堂上 API Manager 的 Rate Limiting policy）
- 規格：/api/v1/openapi.json；互動式文件：/api/docs
"""
import csv
import io
import time
from collections import defaultdict, deque

from flask import Blueprint, Response, current_app, g, jsonify, render_template, request, url_for

from .constants import CATEGORIES, LOCATIONS, STATUS_RESOLVED, STATUSES
from .db import get_db
from .reports import MAX_REPORT_ID, search_reports, validate_report

bp = Blueprint("api", __name__)

API_PREFIX = "/api/v1"
MAX_LIMIT = 100
DEFAULT_LIMIT = 20

# ---------------------------------------------------------------- 共用工具


def api_error(status, code, message, details=None):
    """所有錯誤都用同一個格式：{"error": {"code", "message", "details"}}。"""
    body = {"error": {"code": code, "message": message}}
    if details:
        body["error"]["details"] = details
    return jsonify(body), status


def iso(ts):
    """SQLite 存的是 'YYYY-MM-DD HH:MM:SS'，對外輸出成 ISO 8601。"""
    return ts.replace(" ", "T") if ts else None


def report_to_json(row, full=False):
    data = {
        "id": row["id"],
        "title": row["title"],
        "location": row["location"],
        "category": row["category"],
        "status": row["status"],
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
        "url": url_for("api.get_report", report_id=row["id"], _external=True),
        "web_url": url_for("reports.detail", report_id=row["id"], _external=True),
    }
    if full:
        data["description"] = row["description"]
        # 和網頁版 CF-11 規則一致：只有 Resolved 才公開處理說明
        data["resolution_note"] = (
            row["resolution_note"] if row["status"] == STATUS_RESOLVED else None
        )
    return data


def parse_int(name, default, minimum, maximum):
    raw = request.args.get(name, "").strip()
    if not raw:
        return default, None
    if not raw.isascii() or not raw.isdigit():
        return None, f"'{name}' must be a non-negative integer"
    value = int(raw)
    if value < minimum or value > maximum:
        return None, f"'{name}' must be between {minimum} and {maximum}"
    return value, None


def require_api_key():
    """寫入用的 API Key 檢查。回傳 None 代表通過，否則回傳錯誤回應。"""
    keys = current_app.config.get("API_KEYS") or set()
    sent = request.headers.get("X-API-Key", "")
    if not sent:
        return api_error(401, "missing_api_key", "Send your key in the X-API-Key header.")
    if sent not in keys:
        return api_error(403, "invalid_api_key", "The API key is not valid.")
    return None


# ---------------------------------------------------------------- Rate limit 與 CORS



def _client_ip():
    # 部署在 Render 等平台時，真正的來源 IP 在 X-Forwarded-For 第一個
    forwarded = request.headers.get("X-Forwarded-For", "")
    return forwarded.split(",")[0].strip() or request.remote_addr or "unknown"


@bp.before_app_request
def rate_limit():
    if not request.path.startswith(API_PREFIX) or request.method == "OPTIONS":
        return None
    limit = current_app.config.get("API_RATE_LIMIT", 60)
    if not limit:
        return None
    now = time.monotonic()
    # 每個 app 各自記錄（測試時每個測試都是新的 app，不會互相影響）
    hits = current_app.extensions.setdefault("api_rate_hits", defaultdict(deque))
    window = hits[_client_ip()]
    while window and now - window[0] > 60:
        window.popleft()
    g.rate_remaining = max(limit - len(window) - 1, 0)
    if len(window) >= limit:
        retry = int(60 - (now - window[0])) + 1
        resp, status = api_error(429, "rate_limited",
                                 f"Too many requests: limit is {limit} per minute.")
        resp.headers["Retry-After"] = str(retry)
        resp.headers["X-RateLimit-Limit"] = str(limit)
        resp.headers["X-RateLimit-Remaining"] = "0"
        return resp, status
    window.append(now)
    return None


@bp.after_app_request
def add_api_headers(resp):
    if request.path.startswith(API_PREFIX):
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-API-Key"
        resp.headers["Access-Control-Expose-Headers"] = (
            "Location, X-Total-Count, X-RateLimit-Limit, X-RateLimit-Remaining, Retry-After"
        )
        limit = current_app.config.get("API_RATE_LIMIT", 60)
        if limit and "rate_remaining" in g:
            resp.headers["X-RateLimit-Limit"] = str(limit)
            resp.headers["X-RateLimit-Remaining"] = str(g.rate_remaining)
    return resp


@bp.route(f"{API_PREFIX}/<path:_any>", methods=["OPTIONS"])
def preflight(_any):
    return "", 204


# ---------------------------------------------------------------- 端點


@bp.get(API_PREFIX)
@bp.get(API_PREFIX + "/")
def index():
    return jsonify({
        "name": "CampusFix API",
        "version": "1.0",
        "docs": url_for("api.docs", _external=True),
        "openapi": url_for("api.openapi", _external=True),
        "endpoints": {
            "list_reports": url_for("api.list_reports", _external=True),
            "report_detail": url_for("api.list_reports", _external=True) + "{id}",
            "export_csv": url_for("api.export_csv", _external=True),
            "stats": url_for("api.stats", _external=True),
            "meta": url_for("api.meta", _external=True),
        },
    })


@bp.get(f"{API_PREFIX}/meta")
def meta():
    """表單可用的固定選項，外部系統做下拉選單時可以直接拿。"""
    return jsonify({"locations": LOCATIONS, "categories": CATEGORIES, "statuses": STATUSES})


def _filtered_reports():
    """解析 q / location / status 參數並回傳 (rows, error_response)。"""
    keyword = request.args.get("q", "").strip()
    location = request.args.get("location", "").strip()
    status = request.args.get("status", "").strip()
    details = {}
    if location and location not in LOCATIONS:
        details["location"] = f"Must be one of: {', '.join(LOCATIONS)}"
    if status and status not in STATUSES:
        details["status"] = f"Must be one of: {', '.join(STATUSES)}"
    if details:
        return None, api_error(400, "invalid_query", "Invalid query parameter.", details)
    # 搜尋規則和網頁版完全一樣（CF-9 / CF-10），再額外加上 status 篩選
    rows = search_reports(keyword, location)
    if status:
        rows = [r for r in rows if r["status"] == status]
    return rows, None


@bp.get(f"{API_PREFIX}/reports")
@bp.get(f"{API_PREFIX}/reports/")
def list_reports():
    rows, err = _filtered_reports()
    if err:
        return err
    limit, e1 = parse_int("limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
    offset, e2 = parse_int("offset", 0, 0, 10**9)
    if e1 or e2:
        return api_error(400, "invalid_query", e1 or e2)

    total = len(rows)
    page = rows[offset:offset + limit]
    args = {k: v for k, v in request.args.items() if k not in ("limit", "offset")}
    links = {"self": url_for("api.list_reports", _external=True, limit=limit, offset=offset, **args)}
    if offset + limit < total:
        links["next"] = url_for("api.list_reports", _external=True,
                                limit=limit, offset=offset + limit, **args)
    if offset > 0:
        links["prev"] = url_for("api.list_reports", _external=True,
                                limit=limit, offset=max(offset - limit, 0), **args)
    resp = jsonify({
        "data": [report_to_json(r) for r in page],
        "meta": {"total": total, "limit": limit, "offset": offset},
        "links": links,
    })
    resp.headers["X-Total-Count"] = str(total)
    return resp


@bp.get(f"{API_PREFIX}/reports/<int:report_id>")
def get_report(report_id):
    row = None
    if report_id <= MAX_REPORT_ID:
        row = get_db().execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    if row is None:
        return api_error(404, "not_found", f"Report {report_id} not found.")
    return jsonify({"data": report_to_json(row, full=True)})


@bp.post(f"{API_PREFIX}/reports")
@bp.post(f"{API_PREFIX}/reports/")
def create_report():
    denied = require_api_key()
    if denied:
        return denied
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return api_error(400, "invalid_json", "Send a JSON object with Content-Type: application/json.")
    clean, errors = validate_report(payload)
    if errors:
        return api_error(422, "validation_failed", "Some fields are invalid.", errors)
    db = get_db()
    cur = db.execute(
        "INSERT INTO reports (title, location, category, description) VALUES (?, ?, ?, ?)",
        (clean["title"], clean["location"], clean["category"], clean["description"]),
    )
    db.commit()
    row = db.execute("SELECT * FROM reports WHERE id = ?", (cur.lastrowid,)).fetchone()
    resp = jsonify({"data": report_to_json(row, full=True)})
    resp.status_code = 201
    resp.headers["Location"] = url_for("api.get_report", report_id=row["id"], _external=True)
    return resp


@bp.patch(f"{API_PREFIX}/reports/<int:report_id>")
def update_report_status(report_id):
    """外部系統（例如維修廠商）回報進度；規則和 staff 頁面 CF-13 相同。"""
    denied = require_api_key()
    if denied:
        return denied
    db = get_db()
    row = None
    if report_id <= MAX_REPORT_ID:
        row = db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    if row is None:
        return api_error(404, "not_found", f"Report {report_id} not found.")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return api_error(400, "invalid_json", "Send a JSON object with Content-Type: application/json.")
    status = payload.get("status")
    note = payload.get("resolution_note") or ""
    if not isinstance(note, str):
        return api_error(422, "validation_failed", "Some fields are invalid.",
                         {"resolution_note": "Must be a string"})
    note = note.strip()
    if status not in STATUSES:
        return api_error(422, "validation_failed", "Some fields are invalid.",
                         {"status": f"Must be one of: {', '.join(STATUSES)}"})
    if status == STATUS_RESOLVED and not note:
        return api_error(422, "validation_failed", "Some fields are invalid.",
                         {"resolution_note": "Required when status is Resolved"})
    db.execute(
        "UPDATE reports SET status = ?, resolution_note = ?,"
        " updated_at = datetime('now', 'localtime') WHERE id = ?",
        (status, note or None, report_id),
    )
    db.commit()
    row = db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
    return jsonify({"data": report_to_json(row, full=True)})


@bp.get(f"{API_PREFIX}/stats")
def stats():
    """儀表板用的統計數字，外部網站可以拿來做圖表。"""
    db = get_db()

    def counts(column, keys):
        found = {r[0]: r[1] for r in db.execute(
            f"SELECT {column}, COUNT(*) FROM reports GROUP BY {column}")}
        return {k: found.get(k, 0) for k in keys}

    total = db.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    by_status = counts("status", STATUSES)
    return jsonify({
        "total": total,
        "open": total - by_status[STATUS_RESOLVED],
        "resolution_rate": round(by_status[STATUS_RESOLVED] / total, 3) if total else 0,
        "by_status": by_status,
        "by_location": counts("location", LOCATIONS),
        "by_category": counts("category", CATEGORIES),
    })


@bp.get(f"{API_PREFIX}/reports.csv")
def export_csv():
    """CSV 匯出：可以直接貼到 Google Sheets 的 =IMPORTDATA(網址) 或 Excel。"""
    rows, err = _filtered_reports()
    if err:
        return err
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "title", "location", "category", "status", "created_at", "updated_at"])
    for r in rows:
        writer.writerow([r["id"], r["title"], r["location"], r["category"], r["status"],
                         iso(r["created_at"]), iso(r["updated_at"])])
    # 加 BOM 讓 Excel 正確顯示中文
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "inline; filename=campusfix-reports.csv"})


# ---------------------------------------------------------------- 文件


@bp.get(f"{API_PREFIX}/openapi.json")
def openapi():
    from .openapi_spec import build_spec
    return jsonify(build_spec(request.host_url.rstrip("/")))


@bp.get("/api/docs")
def docs():
    return render_template("api/docs.html")


@bp.get("/api/demo")
def demo():
    """模擬「外部網站」使用這支 API 的範例頁（純前端 fetch）。"""
    return render_template("api/demo.html")
