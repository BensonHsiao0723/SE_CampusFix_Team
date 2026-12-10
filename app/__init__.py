"""CampusFix Flask 應用程式（application factory）。"""
import hashlib
import os

from flask import Flask, flash, redirect, render_template, url_for

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _secret_key(database_url):
    """SECRET_KEY 環境變數優先。雲端沒設定時，從資料庫連線字串（含密碼，不公開）推出一把固定的金鑰，
    讓每台 serverless 機器的登入 session 都能互通；本機才用 Demo 預設值。"""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    if database_url:
        return hashlib.sha256(f"campusfix-session:{database_url}".encode()).hexdigest()
    return "dev-only-change-me"


def _env_flag(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return bool(default)
    return raw.strip().lower() in ("1", "true", "yes", "on")


def create_app(test_config=None):
    from .db import database_url

    # 靜態檔放在 public/static：本機由 Flask 提供，Vercel 則直接由 CDN 提供（網址都是 /static/...）
    app = Flask(__name__, instance_relative_config=True,
                static_folder=os.path.join(PROJECT_ROOT, "public", "static"))
    db_url = database_url()
    # Vercel 上還沒連 Neon 時，唯讀檔案系統只有 /tmp 能寫：先讓網站能開（資料不會永久保存）
    default_sqlite = ("/tmp/campusfix.sqlite" if os.environ.get("VERCEL")
                      else os.path.join(app.instance_path, "campusfix.sqlite"))
    app.config.from_mapping(
        SECRET_KEY=_secret_key(db_url),
        DATABASE=os.environ.get("DATABASE_PATH", default_sqlite),
        DATABASE_URL=db_url,  # 有值就用 Postgres（Neon），沒有就用 SQLite
        # 寄信（Email 驗證、忘記密碼、結案通知）；沒設定就是 Demo 模式，見 app/mail.py
        MAIL_SERVER=os.environ.get("MAIL_SERVER", ""),
        MAIL_PORT=os.environ.get("MAIL_PORT", "587"),
        MAIL_USERNAME=os.environ.get("MAIL_USERNAME", ""),
        MAIL_PASSWORD=os.environ.get("MAIL_PASSWORD", ""),
        MAIL_FROM=os.environ.get("MAIL_FROM", ""),
        # 沒設定 SMTP 時把驗證／重設連結顯示在畫面上：預設只在本機開；公開網站開了等於任何人都能重設密碼
        MAIL_SHOW_LINKS=_env_flag("MAIL_SHOW_LINKS", default=not (db_url or os.environ.get("VERCEL"))),
        # 登入頁顯示 Demo 帳號（上課 Demo 用）；正式使用時設 SHOW_DEMO_ACCOUNTS=0
        SHOW_DEMO_ACCOUNTS=_env_flag("SHOW_DEMO_ACCOUNTS", default=True),
        # 上傳照片的請求大小上限（Vercel 本身限制 4.5 MB；瀏覽器會先把照片縮小再上傳）
        MAX_CONTENT_LENGTH=10 * 1024 * 1024,
        # Vercel Cron 呼叫 /tasks/sla-reminder 時帶的密鑰（在 Vercel 設定環境變數 CRON_SECRET）
        CRON_SECRET=os.environ.get("CRON_SECRET", ""),
        PROJECT_ROOT=PROJECT_ROOT,
    )
    if test_config is not None:
        # 測試一律用暫存的 SQLite，不會連到雲端資料庫
        app.config["DATABASE_URL"] = ""
        app.config.update(test_config)

    # Vercel 的檔案系統是唯讀的；用 Postgres 時不需要 instance 資料夾
    if not app.config["DATABASE_URL"] and not os.environ.get("VERCEL"):
        os.makedirs(app.instance_path, exist_ok=True)
        os.makedirs(os.path.dirname(app.config["DATABASE"]) or ".", exist_ok=True)

    # 雲端部署（Vercel、Render）在 proxy 後面，讓 url_for(_external=True) 產生正確的 https 網址
    if os.environ.get("BEHIND_PROXY") or os.environ.get("VERCEL"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    from . import auth, db, i18n, notifications, reports, security, staff

    db.init_app(app)
    i18n.init_app(app)       # 先決定語言，後面的錯誤頁才會用對的語言
    security.init_app(app)   # CSRF、安全標頭、cookie 設定
    app.register_blueprint(auth.bp)
    app.register_blueprint(reports.bp)
    app.register_blueprint(staff.bp)
    app.register_blueprint(staff.cron_bp)
    app.register_blueprint(notifications.bp)

    # 第一次啟動（例如剛部署到雲端）資料庫還是空的時候，自動建立並放入 Demo 資料
    if not app.config.get("TESTING"):
        db.ensure_db(app)

    @app.route("/")
    def index():
        return redirect(url_for("reports.list_reports"))

    @app.route("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.errorhandler(403)
    def access_denied(error):
        """CF-21：被 staff_required 擋下時，顯示有導覽列的說明頁，而不是 Flask 預設的 Forbidden 頁。

        仍然回傳 403（驗收條件 3），頁面上不放任何 staff 才看得到的資料。
        """
        return render_template("errors/403.html"), 403

    @app.errorhandler(400)
    def bad_request(error):
        """表單過期（CSRF token 不符）或送出的資料不正確。"""
        return render_template("errors/400.html", message=getattr(error, "description", "")), 400

    @app.errorhandler(413)
    def too_large(error):
        """上傳的照片太大（超過 MAX_CONTENT_LENGTH）時，顯示說明而不是預設的錯誤頁。"""
        from .i18n import gettext as _
        flash(_("The photos are too large. Please choose smaller photos (up to 3 photos, 3 MB each)."))
        return redirect(url_for("reports.new_report"))

    @app.errorhandler(404)
    def page_not_found(error):
        """找不到的網址顯示有導覽列的 404 頁。"""
        return render_template("errors/404.html"), 404

    return app
