"""處理歷程（report_events）、站內通知（notifications）與處理時限（SLA）的共用函式。"""
from datetime import datetime, timedelta, timezone

from .constants import ROLE_STAFF, STATUS_RESOLVED
from .db import get_db

# 台灣沒有日光節約時間，固定 UTC+8（Windows 的 Python 沒有內建時區資料庫，所以不用 zoneinfo）
TAIPEI = timezone(timedelta(hours=8))

PRIORITIES = ["Urgent", "Normal", "Low"]
PRIORITY_RANK = {"Urgent": 0, "Normal": 1, "Low": 2}
# 處理時限：送出後幾天內要結案，超過就算逾期
SLA_DAYS = {"Urgent": 1, "Normal": 3, "Low": 7}


def now_local():
    return datetime.now(TAIPEI).replace(tzinfo=None)


def parse_ts(text):
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def due_at(report):
    created = parse_ts(report["created_at"])
    if created is None:
        return None
    return created + timedelta(days=SLA_DAYS.get(report["priority"], SLA_DAYS["Normal"]))


def is_overdue(report, now=None):
    if report["status"] == STATUS_RESOLVED:
        return False
    due = due_at(report)
    return bool(due and (now or now_local()) > due)


# ---------------------------------------------------------------- 處理歷程

def add_event(report_id, kind, actor_id=None, status=None, body=None, internal=False):
    """新增一筆歷程。kind：status / comment / priority / assigned / edited / rating / reopened。"""
    cur = get_db().execute(
        "INSERT INTO report_events (report_id, actor_id, kind, status, body, internal)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (report_id, actor_id, kind, status, body, 1 if internal else 0),
    )
    return cur.lastrowid


def load_events(report_id, include_internal):
    sql = ("SELECT e.id, e.kind, e.status, e.body, e.internal, e.created_at, e.actor_id,"
           " u.username AS actor, u.role AS actor_role"
           " FROM report_events e LEFT JOIN users u ON u.id = e.actor_id WHERE e.report_id = ?")
    if not include_internal:
        sql += " AND e.internal = 0"
    return get_db().execute(sql + " ORDER BY e.created_at, e.id", (report_id,)).fetchall()


# ---------------------------------------------------------------- 站內通知

def notify(user_id, report_id, kind, status=None, skip_user=None):
    """通知一位使用者。skip_user：自己做的動作不用通知自己。"""
    if user_id is None or user_id == skip_user:
        return
    get_db().execute(
        "INSERT INTO notifications (user_id, report_id, kind, status) VALUES (?, ?, ?, ?)",
        (user_id, report_id, kind, status),
    )


def staff_ids():
    return [r[0] for r in get_db().execute(
        "SELECT id FROM users WHERE role = ? AND is_active = 1", (ROLE_STAFF,))]


def notify_handlers(report, kind, skip_user=None):
    """通知負責這筆報修的職員；還沒指派就通知所有職員。"""
    targets = [report["assignee_id"]] if report["assignee_id"] else staff_ids()
    for uid in targets:
        notify(uid, report["id"], kind, skip_user=skip_user)


def unread_count(user_id):
    return get_db().execute(
        "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0", (user_id,)
    ).fetchone()[0]
