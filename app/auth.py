"""登入、登出、角色權限（CF-12），以及期末加的註冊、Email 驗證、忘記密碼。

驗證與重設密碼的連結用 itsdangerous（Flask 內建）簽章，不用另外存資料表：
- 驗證信連結 2 天內有效。
- 重設密碼連結 1 小時內有效，而且綁定目前的密碼雜湊，改過密碼後舊連結就失效（只能用一次）。
"""
import functools
import re

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   session, url_for)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from .constants import ROLE_STAFF, ROLE_STUDENT
from .db import DEMO_USERS, get_db
from .i18n import gettext as _
from .mail import send_email, show_links
from . import security

bp = Blueprint("auth", __name__, url_prefix="/auth")

VERIFY_MAX_AGE = 2 * 24 * 3600   # 驗證信：2 天
RESET_MAX_AGE = 3600              # 重設密碼：1 小時
MIN_PASSWORD = 8
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# 不管帳號存不存在都顯示同一段話，避免有人用來試探哪些 Email 有註冊
FORGOT_SENT_MESSAGE = ("If an account with that email exists, we have sent a link to reset the password. "
                       "The link is valid for 1 hour.")
RESEND_SENT_MESSAGE = ("If that account exists and is not verified yet, we have sent a new verification "
                       "email.")
UNVERIFIED_MESSAGE = "Please verify your email before logging in. Check your inbox for the verification link."
LOCKED_MESSAGE = "Too many failed attempts. Please wait 15 minutes and try again, or reset your password."
DISABLED_MESSAGE = "This account has been disabled. Please contact the facilities office."


def _serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"])


def _demo_link(link):
    """Demo 模式（沒設定 SMTP）時，把連結交給頁面顯示；正式寄信時不顯示。"""
    return link if show_links() else None


# ---------------------------------------------------------------- 每個請求載入目前使用者

@bp.before_app_request
def load_logged_in_user():
    """每個請求開始前執行：依 session 裡的 user_id 找出目前登入的使用者。"""
    user_id = session.get("user_id")
    if user_id is None:
        g.user = None  # 沒登入
    else:
        # g.user 是一列資料，可以用 g.user["username"]、g.user["role"] 取值
        g.user = get_db().execute(
            "SELECT id, username, role, email, is_admin, is_active FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if g.user is not None and not g.user["is_active"]:
            session.clear()  # 帳號被管理者停用：立刻登出
            g.user = None


# ---------------------------------------------------------------- 登入 / 登出（CF-12）

def _find_user(login_name):
    """可以用帳號或 Email 登入（Email 不分大小寫）。"""
    db = get_db()
    if "@" in login_name:
        return db.execute("SELECT * FROM users WHERE email = ?", (login_name.lower(),)).fetchone()
    return db.execute("SELECT * FROM users WHERE username = ?", (login_name,)).fetchone()


def _demo_accounts():
    if not current_app.config.get("SHOW_DEMO_ACCOUNTS"):
        return []
    return [{"username": u, "password": p, "role": r} for u, p, r in DEMO_USERS]


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        # 防暴力破解：同一個 IP 對同一個帳號失敗 5 次，鎖 15 分鐘
        if username and security.login_locked(username):
            return render_template("auth/login.html", demo_accounts=_demo_accounts(),
                                   username=username, error=_(LOCKED_MESSAGE)), 429
        user = _find_user(username) if username else None

        # 帳號不存在或密碼錯誤都顯示同一個訊息，不透露是哪一個錯（驗收條件 4）
        if user is None or not check_password_hash(user["password_hash"], password):
            if username:
                security.hit(security.login_key(username))
            flash(_("Incorrect username or password."))
            return render_template("auth/login.html", demo_accounts=_demo_accounts(),
                                   username=username), 401

        if not user["is_active"]:
            return render_template("auth/login.html", demo_accounts=_demo_accounts(),
                                   username=username, error=_(DISABLED_MESSAGE)), 403

        # 自行註冊的帳號要先完成 Email 驗證才能登入
        if not user["email_verified"]:
            return render_template("auth/login.html", demo_accounts=_demo_accounts(),
                                   username=username, unverified_email=user["email"],
                                   error=_(UNVERIFIED_MESSAGE)), 403

        # 登入成功：先清掉舊的 session，再記住這個使用者的 id
        security.clear(security.login_key(username))
        session.clear()
        session["user_id"] = user["id"]
        # 顯示角色（驗收條件 2）
        flash(_("Signed in as {name} ({role}).", name=user["username"], role=_(user["role"])))
        next_url = request.args.get("next", "")
        # 只接受站內的相對路徑，避免被導到別的網站
        if next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        return redirect(url_for("reports.list_reports"))

    return render_template("auth/login.html", demo_accounts=_demo_accounts())


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("reports.list_reports"))


# ---------------------------------------------------------------- 註冊與 Email 驗證

def _send_verification(user_id, email):
    token = _serializer().dumps({"uid": user_id, "email": email}, salt="verify-email")
    link = url_for("auth.verify_email", token=token, _external=True)
    if not security.mail_allowed():
        return link, False
    sent = send_email(
        email, "Verify your CampusFix account",
        "Welcome to CampusFix!\n\n"
        f"Click this link to verify your email address (valid for 2 days):\n{link}\n\n"
        "If you did not create this account, you can ignore this email.",
    )
    return link, sent


def validate_registration(form):
    username = form.get("username", "").strip()
    email = form.get("email", "").strip().lower()
    password = form.get("password", "")
    confirm = form.get("confirm", "")
    errors = {}
    if not USERNAME_RE.match(username):
        errors["username"] = _("Username must be 3-30 characters: letters, numbers, . _ -")
    if not EMAIL_RE.match(email):
        errors["email"] = _("Please enter a valid email address")
    if len(password) < MIN_PASSWORD:
        errors["password"] = _("Password must be at least {n} characters", n=MIN_PASSWORD)
    elif password != confirm:
        errors["confirm"] = _("Passwords do not match")
    db = get_db()
    if "username" not in errors and db.execute(
            "SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        errors["username"] = _("This username is already taken")
    if "email" not in errors and db.execute(
            "SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        errors["email"] = _("An account with this email already exists")
    return {"username": username, "email": email, "password": password}, errors


@bp.route("/register", methods=["GET", "POST"])
def register():
    """學生自行註冊。教職員（staff）帳號由管理者建立，不能自己註冊。"""
    form, errors = {}, {}
    if request.method == "POST":
        form, errors = validate_registration(request.form)
        if not errors:
            db = get_db()
            cur = db.execute(
                "INSERT INTO users (username, password_hash, role, email, email_verified)"
                " VALUES (?, ?, ?, ?, 0)",
                (form["username"], generate_password_hash(form["password"]), ROLE_STUDENT,
                 form["email"]),
            )
            db.commit()
            link, sent = _send_verification(cur.lastrowid, form["email"])
            return render_template("auth/check_email.html", email=form["email"],
                                   purpose="verify", sent=sent, demo_link=_demo_link(link))
    return render_template("auth/register.html", form=form, errors=errors)


@bp.route("/verify/<token>")
def verify_email(token):
    try:
        data = _serializer().loads(token, salt="verify-email", max_age=VERIFY_MAX_AGE)
    except SignatureExpired:
        flash(_("This verification link has expired. Log in to get a new one."))
        return redirect(url_for("auth.login"))
    except BadSignature:
        flash(_("This verification link is not valid."))
        return redirect(url_for("auth.login"))
    db = get_db()
    db.execute("UPDATE users SET email_verified = 1 WHERE id = ? AND email = ?",
               (data["uid"], data["email"]))
    db.commit()
    flash(_("Email verified. You can log in now."))
    return redirect(url_for("auth.login"))


@bp.route("/resend-verification", methods=["POST"])
def resend_verification():
    email = request.form.get("email", "").strip().lower()
    user = get_db().execute(
        "SELECT id, email, email_verified FROM users WHERE email = ?", (email,)
    ).fetchone() if email else None
    link, sent = None, False
    if user is not None and not user["email_verified"]:
        link, sent = _send_verification(user["id"], user["email"])
    return render_template("auth/check_email.html", email=email, purpose="resend", sent=sent,
                           message=_(RESEND_SENT_MESSAGE), demo_link=_demo_link(link) if link else None)


# ---------------------------------------------------------------- 忘記密碼

def _reset_token(user):
    # 綁定密碼雜湊的最後一段：改過密碼後舊連結就失效
    return _serializer().dumps({"uid": user["id"], "ph": user["password_hash"][-16:]},
                               salt="reset-password")


def _user_from_reset_token(token):
    data = _serializer().loads(token, salt="reset-password", max_age=RESET_MAX_AGE)
    user = get_db().execute("SELECT * FROM users WHERE id = ?", (data["uid"],)).fetchone()
    if user is None or user["password_hash"][-16:] != data["ph"]:
        raise BadSignature("used or unknown")
    return user


@bp.route("/forgot", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not EMAIL_RE.match(email):
            return render_template("auth/forgot.html", email=email,
                                   error=_("Please enter a valid email address")), 400
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        link, sent = None, False
        if user is not None:
            link = url_for("auth.reset_password", token=_reset_token(user), _external=True)
            sent = security.mail_allowed() and send_email(
                email, "Reset your CampusFix password",
                f"Hi {user['username']},\n\n"
                f"Click this link to choose a new password (valid for 1 hour):\n{link}\n\n"
                "If you did not ask to reset your password, you can ignore this email.",
            )
        return render_template("auth/check_email.html", email=email, purpose="reset", sent=sent,
                               message=_(FORGOT_SENT_MESSAGE),
                               demo_link=_demo_link(link) if link else None)
    return render_template("auth/forgot.html")


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    try:
        user = _user_from_reset_token(token)
    except SignatureExpired:
        flash(_("This reset link has expired. Please ask for a new one."))
        return redirect(url_for("auth.forgot_password"))
    except BadSignature:
        flash(_("This reset link is not valid or has already been used."))
        return redirect(url_for("auth.forgot_password"))

    errors = {}
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if len(password) < MIN_PASSWORD:
            errors["password"] = _("Password must be at least {n} characters", n=MIN_PASSWORD)
        elif password != confirm:
            errors["confirm"] = _("Passwords do not match")
        if not errors:
            db = get_db()
            # 能收到重設信就代表這個 Email 是本人的，順便視為已驗證
            db.execute("UPDATE users SET password_hash = ?, email_verified = 1 WHERE id = ?",
                       (generate_password_hash(password), user["id"]))
            db.commit()
            session.clear()
            flash(_("Your password has been changed. Please log in with the new password."))
            return redirect(url_for("auth.login"))
    return render_template("auth/reset.html", username=user["username"], errors=errors)


# ---------------------------------------------------------------- 權限裝飾器

def login_required(view):
    """裝飾器：沒登入的人會被導向登入頁，登入後回到原本的頁面。"""
    @functools.wraps(view)
    def wrapped(**kwargs):
        if g.user is None:
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        return view(**kwargs)
    return wrapped


def staff_required(view):
    """裝飾器：只有 staff 角色能進入，其他人（student、未登入）回傳 403 Forbidden。

    這是伺服器端的檢查（驗收條件 3）：就算有人自己打網址或送出表單也會被擋，
    不是只靠 base.html 把 Staff 連結藏起來。
    """
    @functools.wraps(view)
    def wrapped(**kwargs):
        if g.user is None or g.user["role"] != ROLE_STAFF:
            abort(403)
        return view(**kwargs)
    return wrapped
