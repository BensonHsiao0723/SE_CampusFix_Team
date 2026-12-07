"""CampusFix Flask 應用程式（application factory）。"""
import hashlib
import os

from flask import Flask, redirect, render_template, request, url_for

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _api_keys_from_env():
    """API_KEYS 環境變數，多把金鑰用逗號分隔。沒設定時給一把 Demo 金鑰（README 有寫）。"""
    raw = os.environ.get("API_KEYS", "demo-key-123")
    return {k.strip() for k in raw.split(",") if k.strip()}


def _secret_key(database_url):
    """SECRET_KEY 環境變數優先。雲端沒設定時，從資料庫連線字串（含密碼，不公開）推出一把固定的金鑰，
    讓每台 serverless 機器的登入 session 都能互通；本機才用 Demo 預設值。"""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    if database_url:
        return hashlib.sha256(f"campusfix-session:{database_url}".encode()).hexdigest()
    return "dev-only-change-me"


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
        API_KEYS=_api_keys_from_env(),
        API_RATE_LIMIT=int(os.environ.get("API_RATE_LIMIT", "60")),
        JSON_SORT_KEYS=False,
    )
    if test_config is not None:
        # 測試一律用暫存的 SQLite，不會連到雲端資料庫
        app.config["DATABASE_URL"] = ""
        app.config.update(test_config)
    app.json.sort_keys = False

    # Vercel 的檔案系統是唯讀的；用 Postgres 時不需要 instance 資料夾
    if not app.config["DATABASE_URL"] and not os.environ.get("VERCEL"):
        os.makedirs(app.instance_path, exist_ok=True)
        os.makedirs(os.path.dirname(app.config["DATABASE"]) or ".", exist_ok=True)

    # 雲端部署（Vercel、Render）在 proxy 後面，讓 url_for(_external=True) 產生正確的 https 網址
    if os.environ.get("BEHIND_PROXY") or os.environ.get("VERCEL"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    from . import api, auth, db, reports, staff

    db.init_app(app)
    app.register_blueprint(auth.bp)
    app.register_blueprint(reports.bp)
    app.register_blueprint(staff.bp)
    app.register_blueprint(api.bp)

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

    @app.errorhandler(404)
    def page_not_found(error):
        """網頁端找不到的網址顯示有導覽列的 404 頁；API 路徑維持原本的回應，狀態碼一樣是 404。"""
        if request.path.startswith("/api/"):
            return error
        return render_template("errors/404.html"), 404

    return app
