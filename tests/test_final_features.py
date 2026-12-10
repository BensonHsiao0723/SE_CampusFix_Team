"""期末新增功能：註冊與 Email 驗證、忘記密碼、Demo 帳號、照片、我的報修、結案通知、移除 API。"""
import io
import re

import pytest

from app import create_app
from app.auth import FORGOT_SENT_MESSAGE, UNVERIFIED_MESSAGE
from app.db import get_db, init_db
from conftest import login

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
REPORT = {"title": "Lamp broken", "location": "Library", "category": "Facility",
          "description": "3F desk lamp"}


def outbox(app):
    return app.extensions.setdefault("outbox", [])


def link_in(message):
    return re.search(r"http://localhost(/\S+)", message["body"]).group(1)


def register(client, username="alice", email="alice@example.com", password="secret123",
             confirm=None):
    return client.post("/auth/register", data={
        "username": username, "email": email, "password": password,
        "confirm": password if confirm is None else confirm})


def verified_user(client, app, username="alice", email="alice@example.com"):
    register(client, username, email)
    client.get(link_in(outbox(app)[-1]))
    return username


# ---------------------------------------------------------------- 註冊與 Email 驗證

def test_register_validates_fields(client):
    resp = register(client, username="a", email="nope", password="short")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "Username must be 3-30 characters" in html
    assert "Please enter a valid email address" in html
    assert "Password must be at least 8 characters" in html


def test_register_rejects_mismatch_and_duplicates(client, app):
    assert "Passwords do not match" in register(client, confirm="other123").get_data(as_text=True)
    register(client)
    html = register(client, email="ALICE@example.com").get_data(as_text=True)
    assert "This username is already taken" in html
    assert "An account with this email already exists" in html


def test_new_account_must_verify_email_before_login(client, app):
    resp = register(client)
    assert "Check your email" in resp.get_data(as_text=True)
    assert outbox(app)[-1]["to"] == "alice@example.com"

    resp = login(client, "alice", "secret123")
    assert resp.status_code == 403
    assert UNVERIFIED_MESSAGE in resp.get_data(as_text=True)
    assert "Resend verification email" in resp.get_data(as_text=True)

    resp = client.get(link_in(outbox(app)[-1]))
    assert resp.status_code == 302
    resp = login(client, "alice@example.com", "secret123")  # 也可以用 Email 登入
    assert resp.status_code == 302
    with app.app_context():
        row = get_db().execute("SELECT role, email_verified FROM users WHERE username='alice'").fetchone()
    assert (row["role"], row["email_verified"]) == ("student", 1)


def test_tampered_verification_link_is_rejected(client, app):
    register(client)
    link = link_in(outbox(app)[-1])
    client.get(link[:-3] + "xyz", follow_redirects=True)
    assert login(client, "alice", "secret123").status_code == 403


def test_resend_verification(client, app):
    register(client)
    before = len(outbox(app))
    resp = client.post("/auth/resend-verification", data={"email": "alice@example.com"})
    assert resp.status_code == 200
    assert len(outbox(app)) == before + 1
    # 不存在的 Email：畫面一樣，但不寄信
    client.post("/auth/resend-verification", data={"email": "ghost@example.com"})
    assert len(outbox(app)) == before + 1


# ---------------------------------------------------------------- 忘記密碼

def test_forgot_password_does_not_reveal_accounts(client, app):
    resp = client.post("/auth/forgot", data={"email": "ghost@example.com"})
    assert FORGOT_SENT_MESSAGE in resp.get_data(as_text=True)
    assert outbox(app) == []
    assert client.post("/auth/forgot", data={"email": "bad"}).status_code == 400


def test_reset_password_flow_and_link_is_single_use(client, app):
    verified_user(client, app)
    client.post("/auth/forgot", data={"email": "Alice@Example.com"})
    reset = link_in(outbox(app)[-1])
    assert "/auth/reset/" in reset

    html = client.post(reset, data={"password": "short", "confirm": "short"}).get_data(as_text=True)
    assert "Password must be at least 8 characters" in html
    resp = client.post(reset, data={"password": "newpass123", "confirm": "newpass123"})
    assert resp.status_code == 302

    assert login(client, "alice", "secret123").status_code == 401
    assert login(client, "alice", "newpass123").status_code == 302
    # 同一個連結不能再用一次
    resp = client.get(reset, follow_redirects=True)
    assert "not valid or has already been used" in resp.get_data(as_text=True)


# ---------------------------------------------------------------- Demo 帳號

def test_login_page_lists_demo_accounts(client):
    html = client.get("/auth/login").get_data(as_text=True)
    assert "student1 / student123" in html and "staff1 / staff123" in html
    assert "Staff / Faculty" in html
    assert "Forgot password?" in html and "Create an account" in html


def test_demo_accounts_can_be_hidden(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "x.sqlite"),
                      "SHOW_DEMO_ACCOUNTS": False})
    with app.app_context():
        init_db()
    assert "student123" not in app.test_client().get("/auth/login").get_data(as_text=True)


def test_login_next_only_allows_local_paths(client):
    resp = client.post("/auth/login?next=/reports/mine",
                       data={"username": "student1", "password": "student123"})
    assert resp.headers["Location"].endswith("/reports/mine")
    client.get("/auth/logout")
    resp = client.post("/auth/login?next=//evil.example",
                       data={"username": "student1", "password": "student123"})
    assert resp.headers["Location"].endswith("/reports/")


# ---------------------------------------------------------------- 照片

def submit(client, photos=(), **fields):
    data = dict(REPORT, **fields)
    data["photos"] = [(io.BytesIO(b), name) for b, name in photos]
    return client.post("/reports/new", data=data, content_type="multipart/form-data")


def test_report_with_photos_shows_gallery(client):
    resp = submit(client, [(PNG, "a.png"), (JPEG, "b.jpg")])
    assert resp.status_code == 302
    detail_url = resp.headers["Location"]
    html = client.get(detail_url).get_data(as_text=True)
    assert "Photos (2)" in html
    srcs = re.findall(r'<img src="(/reports/\d+/photos/\d+)"', html)
    assert len(srcs) == 2
    img = client.get(srcs[0])
    assert img.status_code == 200 and img.mimetype == "image/png" and img.data == PNG
    assert client.get(srcs[1]).mimetype == "image/jpeg"


def test_photo_must_belong_to_report(client):
    rid = submit(client, [(PNG, "a.png")]).headers["Location"].rsplit("/", 1)[1]
    other = submit(client).headers["Location"].rsplit("/", 1)[1]
    html = client.get(f"/reports/{rid}").get_data(as_text=True)
    pid = re.search(r"/photos/(\d+)", html).group(1)
    assert client.get(f"/reports/{other}/photos/{pid}").status_code == 404
    assert client.get(f"/reports/{rid}/photos/99999").status_code == 404


def test_rejects_non_images_and_too_many_photos(client, app):
    html = submit(client, [(b"%PDF-1.7 not an image", "x.png")]).get_data(as_text=True)
    assert "Photos must be JPEG, PNG, GIF or WebP images" in html
    html = submit(client, [(PNG, f"{i}.png") for i in range(4)]).get_data(as_text=True)
    assert "You can attach up to 3 photos" in html
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM reports").fetchone()[0] == 0


def test_report_without_photos_still_works(client):
    resp = submit(client)
    assert resp.status_code == 302
    assert "Photos (" not in client.get(resp.headers["Location"]).get_data(as_text=True)


# ---------------------------------------------------------------- 我的報修

def test_my_reports_requires_login(client):
    resp = client.get("/reports/mine")
    assert resp.status_code == 302 and "/auth/login" in resp.headers["Location"]


def test_my_reports_shows_only_own_reports_and_resolution(client, app):
    submit(client, title="Anonymous report")
    login(client, "student1", "student123")
    rid = submit(client, title="My broken door").headers["Location"].rsplit("/", 1)[1]
    with app.app_context():
        db = get_db()
        db.execute("UPDATE reports SET status='Resolved', resolution_note='Door fixed' WHERE id=?", (rid,))
        db.commit()
    html = client.get("/reports/mine").get_data(as_text=True)
    assert "My broken door" in html and "Door fixed" in html
    assert "Anonymous report" not in html
    assert "Your report" in client.get(f"/reports/{rid}").get_data(as_text=True)


def test_nav_shows_my_reports_only_when_logged_in(client):
    assert "My reports" not in client.get("/reports/").get_data(as_text=True)
    login(client, "student1", "student123")
    assert "My reports" in client.get("/reports/").get_data(as_text=True)


# ---------------------------------------------------------------- 結案通知

def test_reporter_gets_email_when_resolved(client, app):
    verified_user(client, app)
    login(client, "alice", "secret123")
    rid = submit(client).headers["Location"].rsplit("/", 1)[1]
    client.get("/auth/logout")
    login(client, "staff1", "staff123")
    before = len(outbox(app))
    client.post(f"/staff/reports/{rid}/status", data={"status": "Resolved", "resolution_note": "Bulb replaced"})
    assert len(outbox(app)) == before + 1
    mail = outbox(app)[-1]
    assert mail["to"] == "alice@example.com" and "Bulb replaced" in mail["body"]
    # 已經是 Resolved 再存一次，不會重複寄
    client.post(f"/staff/reports/{rid}/status", data={"status": "Resolved", "resolution_note": "Again"})
    assert len(outbox(app)) == before + 1


# ---------------------------------------------------------------- 舊資料庫升級

def test_old_database_is_upgraded_without_losing_data(tmp_path):
    """期末改版前的資料庫沒有 email 欄位和照片表；啟動時自動補上，原本的帳號與報修都還在。"""
    import sqlite3
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, role TEXT NOT NULL);
        CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            location TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Submitted', resolution_note TEXT, created_by INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
        INSERT INTO users (username, password_hash, role) VALUES ('old', 'x', 'student');
        INSERT INTO reports (title, location, category, description) VALUES ('Old one', 'Library', 'Other', 'd');
    """)
    con.commit()
    con.close()

    app = create_app({"DATABASE": str(path)})  # 不是 TESTING：會執行 ensure_db 升級
    with app.app_context():
        db = get_db()
        assert db.execute("SELECT email_verified FROM users WHERE username='old'").fetchone()[0] == 1
        assert db.execute("SELECT title FROM reports").fetchone()[0] == "Old one"
        assert db.execute("SELECT COUNT(*) FROM report_photos").fetchone()[0] == 0


# ---------------------------------------------------------------- 統計與移除 API

def test_list_page_stats_are_rendered_on_server(client):
    submit(client)
    html = client.get("/reports/").get_data(as_text=True)
    assert 'id="stats"' in html and "hidden" not in html.split('id="stats"')[1][:40]
    assert "0%" in html


@pytest.mark.parametrize("url", ["/api/v1/reports", "/api/v1/stats", "/api/docs", "/api/demo"])
def test_api_was_removed(client, url):
    assert client.get(url).status_code == 404
