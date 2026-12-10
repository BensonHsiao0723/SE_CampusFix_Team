"""大升級的功能：中英文、安全性、處理歷程與留言、+1、評分與重開、編輯撤回、職員後台、
統計、CSV、QR Code、帳號管理、通知、逾期提醒、PWA、匿名、樓層教室。"""
import re
import sys
from pathlib import Path

import pytest

from app import create_app
from app.db import get_db, init_db
from conftest import login

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

REPORT = {"title": "Lamp broken", "location": "Library", "category": "Facility",
          "description": "3F desk lamp", "room": "3F Room 301"}


def submit(client, **fields):
    resp = client.post("/reports/new", data=dict(REPORT, **fields))
    assert resp.status_code == 302, resp.get_data(as_text=True)[:500]
    return int(resp.headers["Location"].rsplit("/", 1)[1])


def row(app, sql, params=()):
    with app.app_context():
        return get_db().execute(sql, params).fetchone()


def make_user(app, username="alice", role="student", email=None, admin=0):
    from werkzeug.security import generate_password_hash
    with app.app_context():
        db = get_db()
        db.execute("INSERT INTO users (username, password_hash, role, email, is_admin) VALUES (?, ?, ?, ?, ?)",
                   (username, generate_password_hash("secret123"), role, email, admin))
        db.commit()


# ---------------------------------------------------------------- 中英文

def test_default_language_is_english(client):
    html = client.get("/reports/").get_data(as_text=True)
    assert "Report a problem" in html and 'lang="en"' in html


def test_chinese_browser_gets_chinese(client):
    html = client.get("/reports/", headers={"Accept-Language": "zh-TW,zh;q=0.9"}).get_data(as_text=True)
    assert "我要報修" in html and 'lang="zh-Hant"' in html
    assert "全部報修" in html


def test_language_switch_is_remembered(client):
    resp = client.get("/lang/zh?next=/reports/new")
    assert resp.status_code == 302 and "lang=zh" in resp.headers["Location"]
    client.get(resp.headers["Location"])
    assert "送出報修" in client.get("/reports/new").get_data(as_text=True)
    client.get("/reports/?lang=en")
    assert "Submit report" in client.get("/reports/new").get_data(as_text=True)


def test_every_string_has_a_chinese_translation():
    from extract_strings import extract
    from app.translations_zh import ZH
    missing = sorted(k for k in extract() if k not in ZH)
    assert missing == []


def test_stored_values_stay_english_in_chinese_ui(client, app):
    client.get("/reports/?lang=zh")
    rid = submit(client)
    assert row(app, "SELECT location, status FROM reports WHERE id = ?", (rid,))[:] == ("Library", "Submitted")
    html = client.get(f"/reports/{rid}").get_data(as_text=True)
    assert "圖書館" in html and "已送出" in html


# ---------------------------------------------------------------- 安全性

@pytest.fixture
def secure_app(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "s.sqlite"), "CSRF_ENABLED": True})
    with app.app_context():
        init_db()
    return app


def csrf_from(html):
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def test_csrf_blocks_forms_without_token(secure_app):
    c = secure_app.test_client()
    resp = c.post("/reports/new", data=REPORT)
    assert resp.status_code == 400
    assert "The form expired" in resp.get_data(as_text=True)
    token = csrf_from(c.get("/reports/new").get_data(as_text=True))
    assert c.post("/reports/new", data=dict(REPORT, csrf_token=token)).status_code == 302
    assert c.post("/reports/new", data=dict(REPORT, csrf_token="wrong")).status_code == 400


def test_login_is_locked_after_five_failures(client):
    for _ in range(5):
        assert login(client, "staff1", "nope").status_code == 401
    resp = login(client, "staff1", "staff123")  # 密碼正確也先擋下
    assert resp.status_code == 429 and "Too many failed attempts" in resp.get_data(as_text=True)


def test_successful_login_resets_failures(client):
    for _ in range(4):
        login(client, "staff1", "nope")
    assert login(client, "staff1", "staff123").status_code == 302


def test_email_sending_is_rate_limited(client, app):
    for i in range(12):
        client.post("/auth/register", data={"username": f"user{i}", "email": f"u{i}@example.com",
                                            "password": "secret123", "confirm": "secret123"})
    assert len(app.extensions.get("outbox", [])) == 10


def test_security_headers(client):
    resp = client.get("/reports/")
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_disabled_account_cannot_log_in(client, app):
    make_user(app, "bob")
    with app.app_context():
        get_db().execute("UPDATE users SET is_active = 0 WHERE username = 'bob'")
        get_db().commit()
    resp = login(client, "bob", "secret123")
    assert resp.status_code == 403 and "disabled" in resp.get_data(as_text=True)


# ---------------------------------------------------------------- 送出報修：樓層教室、匿名、QR 預填

def test_room_is_saved_and_shown(client, app):
    rid = submit(client)
    assert row(app, "SELECT room FROM reports WHERE id = ?", (rid,))[0] == "3F Room 301"
    assert "3F Room 301" in client.get(f"/reports/{rid}").get_data(as_text=True)


def test_qr_link_prefills_location(client):
    html = client.get("/reports/new?location=Library&room=2F").get_data(as_text=True)
    assert "<option selected>Library</option>" in html and 'value="2F"' in html
    assert "<option selected>Mars</option>" not in client.get("/reports/new?location=Mars").get_data(as_text=True)


def test_anonymous_report_hides_reporter_from_staff(client, app):
    login(client, "student1", "student123")
    rid = submit(client, anonymous="1")
    named = submit(client)
    client.get("/auth/logout")
    login(client, "staff1", "staff123")
    assert "<i>Anonymous</i>" in client.get(f"/reports/{rid}").get_data(as_text=True)
    assert "Reported by: student1" in client.get(f"/reports/{named}").get_data(as_text=True)
    # 報修人自己還是看得到
    client.get("/auth/logout")
    login(client, "student1", "student123")
    assert "Lamp broken" in client.get("/reports/mine").get_data(as_text=True)


def test_list_status_filter_and_pagination(client, app):
    ids = [submit(client, title=f"Item {i}") for i in range(23)]
    with app.app_context():
        get_db().execute("UPDATE reports SET status = 'Resolved' WHERE id = ?", (ids[0],))
        get_db().commit()
    html = client.get("/reports/?status=Resolved").get_data(as_text=True)
    assert "Item 0" in html and "Item 1<" not in html
    page1 = client.get("/reports/").get_data(as_text=True)
    assert "Page 1 of 2" in page1 and "Item 22" in page1 and "Item 0<" not in page1
    assert "Item 0" in client.get("/reports/?page=2").get_data(as_text=True)


# ---------------------------------------------------------------- 處理歷程與留言

def test_status_change_appears_in_timeline_and_notifies_reporter(client, app):
    login(client, "student1", "student123")
    rid = submit(client)
    client.get("/auth/logout")
    login(client, "staff1", "staff123")
    client.post(f"/staff/reports/{rid}/status", data={"status": "In Progress"})
    html = client.get(f"/reports/{rid}").get_data(as_text=True)
    assert "changed the status to" in html
    student = row(app, "SELECT id FROM users WHERE username = 'student1'")[0]
    assert row(app, "SELECT kind, status FROM notifications WHERE user_id = ?", (student,))[:] == ("status", "In Progress")
    # 第一次處理時自動指派給自己
    assert row(app, "SELECT u.username FROM reports r JOIN users u ON u.id = r.assignee_id WHERE r.id = ?", (rid,))[0] == "staff1"


def test_comments_permissions_and_internal_notes(client, app):
    login(client, "student1", "student123")
    rid = submit(client)
    assert client.post(f"/reports/{rid}/comments", data={"body": "It is the left one"}).status_code == 302
    client.get("/auth/logout")

    make_user(app, "carol")
    login(client, "carol", "secret123")
    assert client.post(f"/reports/{rid}/comments", data={"body": "hi"}).status_code == 403
    client.get("/auth/logout")

    login(client, "staff1", "staff123")
    client.post(f"/reports/{rid}/comments", data={"body": "Parts ordered from vendor", "internal": "1"})
    client.post(f"/reports/{rid}/comments", data={"body": "We will fix it tomorrow"})
    staff_view = client.get(f"/reports/{rid}").get_data(as_text=True)
    assert "Parts ordered from vendor" in staff_view and "It is the left one" in staff_view
    client.get("/auth/logout")

    login(client, "student1", "student123")
    student_view = client.get(f"/reports/{rid}").get_data(as_text=True)
    assert "We will fix it tomorrow" in student_view
    assert "Parts ordered from vendor" not in student_view
    assert "New message on" in client.get("/notifications").get_data(as_text=True)


def test_empty_comment_is_rejected(client):
    login(client, "student1", "student123")
    rid = submit(client)
    resp = client.post(f"/reports/{rid}/comments", data={"body": "   "}, follow_redirects=True)
    assert "Please write a message" in resp.get_data(as_text=True)


# ---------------------------------------------------------------- 我也遇到

def test_me_too_toggles_and_blocks_own_report(client, app):
    login(client, "student1", "student123")
    rid = submit(client)
    resp = client.post(f"/reports/{rid}/vote", follow_redirects=True)
    assert "This is your own report." in resp.get_data(as_text=True)
    client.get("/auth/logout")
    make_user(app, "dave")
    login(client, "dave", "secret123")
    client.post(f"/reports/{rid}/vote")
    assert row(app, "SELECT COUNT(*) FROM report_votes WHERE report_id = ?", (rid,))[0] == 1
    assert "+1" in client.get("/reports/").get_data(as_text=True)
    client.post(f"/reports/{rid}/vote")
    assert row(app, "SELECT COUNT(*) FROM report_votes WHERE report_id = ?", (rid,))[0] == 0


def test_vote_requires_login(client):
    rid = submit(client)
    assert "/auth/login" in client.post(f"/reports/{rid}/vote").headers["Location"]


# ---------------------------------------------------------------- 評分、重新開啟

def resolved_report(client, app):
    login(client, "student1", "student123")
    rid = submit(client)
    client.get("/auth/logout")
    login(client, "staff1", "staff123")
    client.post(f"/staff/reports/{rid}/status", data={"status": "Resolved", "resolution_note": "Bulb replaced"})
    client.get("/auth/logout")
    login(client, "student1", "student123")
    return rid


def test_rating_after_resolved(client, app):
    rid = resolved_report(client, app)
    assert "Was it fixed properly?" in client.get(f"/reports/{rid}").get_data(as_text=True)
    assert client.post(f"/reports/{rid}/rate", data={"rating": "9"}, follow_redirects=True).status_code == 200
    assert row(app, "SELECT rating FROM reports WHERE id = ?", (rid,))[0] is None
    client.post(f"/reports/{rid}/rate", data={"rating": "4", "rating_comment": "Quick!"})
    assert row(app, "SELECT rating, rating_comment FROM reports WHERE id = ?", (rid,))[:] == (4, "Quick!")
    assert "rated the repair 4/5" in client.get(f"/reports/{rid}").get_data(as_text=True)


def test_reopen_needs_reason_and_resets_status(client, app):
    rid = resolved_report(client, app)
    client.post(f"/reports/{rid}/reopen", data={"reason": ""})
    assert row(app, "SELECT status FROM reports WHERE id = ?", (rid,))[0] == "Resolved"
    client.post(f"/reports/{rid}/reopen", data={"reason": "Still flickering"})
    r = row(app, "SELECT status, resolved_at FROM reports WHERE id = ?", (rid,))
    assert (r["status"], r["resolved_at"]) == ("Submitted", None)
    assert "Still flickering" in client.get(f"/reports/{rid}").get_data(as_text=True)


def test_only_reporter_can_rate(client, app):
    rid = resolved_report(client, app)
    client.get("/auth/logout")
    login(client, "staff1", "staff123")
    assert client.post(f"/reports/{rid}/rate", data={"rating": "5"}).status_code == 403


# ---------------------------------------------------------------- 編輯、撤回

def test_edit_and_withdraw_only_while_submitted(client, app):
    login(client, "student1", "student123")
    rid = submit(client)
    assert client.get(f"/reports/{rid}/edit").status_code == 200
    client.post(f"/reports/{rid}/edit", data=dict(REPORT, title="Lamp broken again"))
    assert row(app, "SELECT title FROM reports WHERE id = ?", (rid,))[0] == "Lamp broken again"
    with app.app_context():
        get_db().execute("UPDATE reports SET status = 'In Progress' WHERE id = ?", (rid,))
        get_db().commit()
    resp = client.post(f"/reports/{rid}/withdraw", follow_redirects=True)
    assert "can be withdrawn" in resp.get_data(as_text=True)
    other = submit(client)
    client.post(f"/reports/{other}/withdraw")
    assert row(app, "SELECT COUNT(*) FROM reports WHERE id = ?", (other,))[0] == 0


def test_others_cannot_edit(client, app):
    rid = submit(client)  # 沒登入送出的報修
    login(client, "student1", "student123")
    assert client.get(f"/reports/{rid}/edit").status_code == 403


# ---------------------------------------------------------------- 職員後台

def test_dashboard_filters_sort_and_overdue(client, app):
    a = submit(client, title="Old urgent leak")
    b = submit(client, title="New low issue")
    with app.app_context():
        db = get_db()
        db.execute("UPDATE reports SET priority = 'Urgent', created_at = '2020-01-01 08:00:00' WHERE id = ?", (a,))
        db.execute("UPDATE reports SET priority = 'Low' WHERE id = ?", (b,))
        db.commit()
    login(client, "staff1", "staff123")
    html = client.get("/staff/?status=open&overdue=1").get_data(as_text=True)
    assert "Old urgent leak" in html and "New low issue" not in html
    html = client.get("/staff/?priority=Low").get_data(as_text=True)
    assert "New low issue" in html and "Old urgent leak" not in html
    html = client.get("/staff/?sort=priority").get_data(as_text=True)
    assert html.index("Old urgent leak") < html.index("New low issue")
    assert "Overdue" in client.get("/staff/").get_data(as_text=True)


def test_assignment_and_priority(client, app):
    rid = submit(client)
    login(client, "staff1", "staff123")
    staff_id = row(app, "SELECT id FROM users WHERE username = 'staff1'")[0]
    client.post(f"/staff/reports/{rid}/assignment", data={"priority": "Urgent", "assignee_id": str(staff_id)})
    r = row(app, "SELECT priority, assignee_id FROM reports WHERE id = ?", (rid,))
    assert (r["priority"], r["assignee_id"]) == ("Urgent", staff_id)
    assert "set the priority to" in client.get(f"/reports/{rid}").get_data(as_text=True)
    student_id = row(app, "SELECT id FROM users WHERE username = 'student1'")[0]
    resp = client.post(f"/staff/reports/{rid}/assignment", data={"priority": "Urgent", "assignee_id": str(student_id)},
                       follow_redirects=True)
    assert "Please choose a staff member" in resp.get_data(as_text=True)


def test_status_update_can_return_to_detail_page(client):
    rid = submit(client)
    login(client, "staff1", "staff123")
    resp = client.post(f"/staff/reports/{rid}/status", data={"status": "In Progress", "next": f"/reports/{rid}"})
    assert resp.headers["Location"].endswith(f"/reports/{rid}")
    resp = client.post(f"/staff/reports/{rid}/status", data={"status": "In Progress", "next": "//evil.example"})
    assert resp.headers["Location"].endswith("/staff/")


def test_analytics_and_csv(client, app):
    submit(client)
    rid = submit(client, title="Done one")
    login(client, "staff1", "staff123")
    client.post(f"/staff/reports/{rid}/status", data={"status": "Resolved", "resolution_note": "ok"})
    html = client.get("/staff/analytics").get_data(as_text=True)
    assert "Reports per month" in html and "Average time to fix" in html
    csv = client.get("/staff/export.csv")
    assert csv.mimetype == "text/csv"
    text = csv.get_data(as_text=True).lstrip("﻿")
    assert text.splitlines()[0].startswith("id,title,location,room")
    assert "Done one" in text


def test_qr_codes_page(client):
    login(client, "staff1", "staff123")
    html = client.get("/staff/qr?location=Library&rooms=3F+Room+301").get_data(as_text=True)
    assert "<svg" in html and "3F Room 301" in html
    assert html.count('class="qr-card"') == 1


def test_staff_pages_need_staff(client):
    login(client, "student1", "student123")
    for url in ["/staff/analytics", "/staff/qr", "/staff/export.csv", "/staff/users"]:
        assert client.get(url).status_code == 403, url


# ---------------------------------------------------------------- 帳號管理

def test_admin_creates_staff_and_changes_roles(client, app):
    login(client, "staff1", "staff123")
    client.post("/staff/users", data={"username": "tech1", "email": "tech@example.com", "password": "secret123"})
    assert row(app, "SELECT role FROM users WHERE username = 'tech1'")[0] == "staff"
    student_id = row(app, "SELECT id FROM users WHERE username = 'student1'")[0]
    client.post(f"/staff/users/{student_id}", data={"action": "toggle_active"})
    assert row(app, "SELECT is_active FROM users WHERE id = ?", (student_id,))[0] == 0
    me = row(app, "SELECT id FROM users WHERE username = 'staff1'")[0]
    resp = client.post(f"/staff/users/{me}", data={"action": "toggle_admin"}, follow_redirects=True)
    assert "You cannot change your own account here." in resp.get_data(as_text=True)


def test_non_admin_staff_cannot_manage_accounts(client, app):
    make_user(app, "tech2", role="staff")
    login(client, "tech2", "secret123")
    assert client.get("/staff/").status_code == 200
    assert client.get("/staff/users").status_code == 403


# ---------------------------------------------------------------- 通知

def test_notifications_bell_and_mark_read(client, app):
    login(client, "student1", "student123")
    rid = submit(client)
    client.get("/auth/logout")
    login(client, "staff1", "staff123")
    client.post(f"/staff/reports/{rid}/status", data={"status": "In Progress"})
    client.get("/auth/logout")
    login(client, "student1", "student123")
    assert 'class="bell-count">1<' in client.get("/reports/").get_data(as_text=True)
    nid = row(app, "SELECT id FROM notifications ORDER BY id DESC")[0]
    resp = client.get(f"/notifications/{nid}")
    assert f"/reports/{rid}" in resp.headers["Location"]
    assert "bell-count" not in client.get("/reports/").get_data(as_text=True)


# ---------------------------------------------------------------- 逾期提醒

def test_sla_reminder_needs_secret(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "c.sqlite"), "CRON_SECRET": "s3"})
    with app.app_context():
        init_db()
        db = get_db()
        db.execute("INSERT INTO reports (title, location, category, description, created_at)"
                   " VALUES ('Old', 'Library', 'Other', 'd', '2020-01-01 00:00:00')")
        db.commit()
    c = app.test_client()
    assert c.get("/tasks/sla-reminder").status_code == 404
    resp = c.get("/tasks/sla-reminder", headers={"Authorization": "Bearer s3"})
    assert resp.status_code == 200 and resp.get_json()["overdue"] == 1
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM notifications WHERE kind = 'overdue'").fetchone()[0] >= 1


# ---------------------------------------------------------------- PWA

def test_pwa_files(client):
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and "serviceWorker" not in sw.get_data(as_text=True)
    assert sw.headers["Service-Worker-Allowed"] == "/"
    assert client.get("/static/manifest.webmanifest").status_code == 200
    assert client.get("/offline").status_code == 200
    assert 'rel="manifest"' in client.get("/reports/").get_data(as_text=True)


# ---------------------------------------------------------------- 寄信設定狀態與測試信

def test_accounts_page_shows_mail_status_and_test_email(client, app):
    login(client, "staff1", "staff123")
    html = client.get("/staff/users").get_data(as_text=True)
    assert "Email and reminders" in html and "Not set up." in html
    resp = client.post("/staff/users/test-email", data={"to": "me@example.com"}, follow_redirects=True)
    assert "Email is not set up yet" in resp.get_data(as_text=True)


def test_test_email_reports_gmail_login_failure(client, app, monkeypatch):
    import smtplib

    class FailingSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, **k):
            pass

        def login(self, user, password):
            assert " " not in password  # 貼上時的空格會被去掉
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    app.config.update(TESTING=False, MAIL_SERVER="smtp.gmail.com", MAIL_USERNAME="x@gmail.com",
                      MAIL_PASSWORD="abcd efgh ijkl mnop", CSRF_ENABLED=False)
    monkeypatch.setattr(smtplib, "SMTP", FailingSMTP)
    login(client, "staff1", "staff123")
    resp = client.post("/staff/users/test-email", data={"to": "me@example.com"}, follow_redirects=True)
    assert "Gmail rejected the login" in resp.get_data(as_text=True)


def test_test_email_is_admin_only(client):
    login(client, "student1", "student123")
    assert client.post("/staff/users/test-email", data={"to": "me@example.com"}).status_code == 403
