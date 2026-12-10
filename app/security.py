"""安全性：CSRF 保護、防暴力破解／防濫用的次數限制、安全相關的 HTTP 標頭。

- CSRF：每個 session 一組隨機 token，所有表單都帶 <input name="csrf_token">（base.html 的 csrf_field()），
  POST 時比對不符就拒絕（400）。這樣別的網站沒辦法偷偷替已登入的使用者送出表單。
- 次數限制：存在資料庫（Vercel 同時有好幾台機器，記在記憶體會各算各的）。
  登入失敗 5 次就鎖 15 分鐘；寄信（註冊、重寄驗證、忘記密碼）每個 IP 每小時最多 10 封。
"""
import hmac
import secrets
import time

from flask import abort, current_app, request, session
from markupsafe import Markup

from .db import get_db

CSRF_FIELD = "csrf_token"


# ---------------------------------------------------------------- CSRF

def csrf_token():
    token = session.get(CSRF_FIELD)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_FIELD] = token
    return token


def csrf_field():
    return Markup(f'<input type="hidden" name="{CSRF_FIELD}" value="{csrf_token()}">')


def csrf_enabled():
    cfg = current_app.config
    # 測試預設關閉（舊測試直接 POST 表單）；tests/test_upgrade_features.py 會明確打開來測
    return cfg.get("CSRF_ENABLED", not cfg.get("TESTING"))


def check_csrf():
    if request.method != "POST" or not csrf_enabled():
        return
    if request.endpoint in current_app.config.get("CSRF_EXEMPT", set()):
        return
    sent = request.form.get(CSRF_FIELD) or request.headers.get("X-CSRF-Token", "")
    expected = session.get(CSRF_FIELD, "")
    if not expected or not hmac.compare_digest(sent, expected):
        abort(400, description="The form expired or was sent from another site. Please go back, "
                               "reload the page and try again.")


# ---------------------------------------------------------------- 次數限制

def client_ip():
    # Vercel 在 proxy 後面：ProxyFix 已經把 X-Forwarded-For 的第一個 IP 放進 remote_addr
    return request.remote_addr or "unknown"


def _now():
    return int(time.time())


def hit(key):
    """記錄一次事件（例如一次登入失敗）。"""
    db = get_db()
    db.execute("INSERT INTO rate_limits (key, ts) VALUES (?, ?)", (key, _now()))
    # 順便清掉一天前的舊紀錄，資料表不會一直變大
    db.execute("DELETE FROM rate_limits WHERE ts < ?", (_now() - 86400,))
    db.commit()


def count(key, window):
    row = get_db().execute("SELECT COUNT(*) FROM rate_limits WHERE key = ? AND ts > ?",
                           (key, _now() - window)).fetchone()
    return row[0]


def clear(key):
    db = get_db()
    db.execute("DELETE FROM rate_limits WHERE key = ?", (key,))
    db.commit()


LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW = 15 * 60
MAIL_MAX_PER_HOUR = 10


def login_key(username):
    return f"login:{client_ip()}:{username.lower()}"


def login_locked(username):
    return count(login_key(username), LOGIN_WINDOW) >= LOGIN_MAX_FAILURES


def mail_allowed():
    """每個 IP 每小時最多觸發幾次寄信；超過回傳 False（呼叫端照樣顯示同一個畫面，只是不寄）。"""
    key = f"mail:{client_ip()}"
    if count(key, 3600) >= MAIL_MAX_PER_HOUR:
        return False
    hit(key)
    return True


# ---------------------------------------------------------------- HTTP 標頭

def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=()")
    return resp


def init_app(app):
    app.before_request(check_csrf)
    app.after_request(security_headers)
    app.jinja_env.globals.update(csrf_token=csrf_token, csrf_field=csrf_field)
    # 正式環境的 session cookie：只走 HTTPS、JavaScript 讀不到、跨站請求不帶
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    if app.config.get("DATABASE_URL"):
        app.config["SESSION_COOKIE_SECURE"] = True
