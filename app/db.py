"""資料庫連線與初始化。

- 本機開發與測試：SQLite，資料存在 instance/campusfix.sqlite，重開程式後仍會保留。
- 雲端（Vercel）：設定環境變數 DATABASE_URL（Neon Postgres）時改連 Postgres。
  Vercel 的檔案系統是唯讀、而且每次請求可能在不同機器上執行，SQLite 檔案無法保存資料。

各模組的 SQL 維持 SQLite 寫法（? 參數、datetime('now', 'localtime')、LIKE），
連到 Postgres 時由 _PgConnection 轉成對應語法，所以搜尋、送出、改狀態的邏輯完全不用改。
"""
import os
import re
import sqlite3

import click
from flask import current_app, g
from werkzeug.security import generate_password_hash

from .constants import ROLE_STAFF, ROLE_STUDENT

# 示範帳號（虛構資料，只供 Demo 使用；README 會列出）
DEMO_USERS = [
    ("student1", "student123", ROLE_STUDENT),
    ("staff1", "staff123", ROLE_STAFF),
]

# 雲端資料庫的時鐘是 UTC；畫面上的時間一律用台灣時間，和本機 SQLite 的 'localtime' 一致
APP_TIMEZONE = "Asia/Taipei"


def database_url():
    """Neon / Vercel Postgres 整合會設定 DATABASE_URL（或 POSTGRES_URL）。沒設定就用 SQLite。"""
    return os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or ""


def using_postgres(app=None):
    app = app or current_app
    return bool(app.config.get("DATABASE_URL"))


# ---------------------------------------------------------------- Postgres 轉接層

_PG_NOW = f"to_char(now() AT TIME ZONE '{APP_TIMEZONE}', 'YYYY-MM-DD HH24:MI:SS')"


def to_pg_sql(sql):
    """把專案裡的 SQLite 寫法轉成 Postgres 寫法（只處理本專案用到的語法）。

    - ? 參數 -> %s（psycopg 的參數格式；SQL 裡原本的 % 要先變成 %%）
    - datetime('now', 'localtime') -> 台灣時間的 'YYYY-MM-DD HH:MM:SS' 字串
    - LIKE -> ILIKE：SQLite 的 LIKE 不分大小寫，Postgres 要用 ILIKE 才一樣（CF-9 AC2）
    """
    sql = sql.replace("%", "%%").replace("?", "%s")
    sql = re.sub(r"datetime\('now',\s*'localtime'\)", _PG_NOW, sql)
    sql = re.sub(r"\bLIKE\b", "ILIKE", sql)
    return sql


class _PgRow:
    """行為和 sqlite3.Row 一樣：可以用 row["title"]、row[0]、dict(row)、Jinja 的 selectattr。"""

    __slots__ = ("_values", "_index")

    def __init__(self, keys, values):
        self._values = tuple(values)
        self._index = {k: i for i, k in enumerate(keys)}

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        return self._values[self._index[key]]

    def keys(self):
        return list(self._index)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)


def _row_factory(cursor):
    keys = [c.name for c in cursor.description] if cursor.description else []
    return lambda values: _PgRow(keys, values)


class _PgCursor:
    def __init__(self, cursor, lastrowid=None):
        self._cursor = cursor
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)


class _PgConnection:
    """把 psycopg 連線包成 sqlite3.Connection 的介面（execute / executemany / commit / close）。"""

    def __init__(self, url):
        import psycopg  # 只有雲端才需要；本機只用 SQLite 時不必安裝

        self._conn = psycopg.connect(url, row_factory=_row_factory, prepare_threshold=None)

    def execute(self, sql, params=()):
        pg_sql = to_pg_sql(sql)
        is_insert = pg_sql.lstrip().upper().startswith("INSERT")
        if is_insert and "RETURNING" not in pg_sql.upper():
            pg_sql += " RETURNING id"  # Postgres 沒有 lastrowid，用 RETURNING 取回新 ID
        cur = self._conn.cursor()
        cur.execute(pg_sql, tuple(params))
        lastrowid = cur.fetchone()[0] if is_insert else None
        return _PgCursor(cur, lastrowid)

    def executemany(self, sql, seq):
        cur = self._conn.cursor()
        cur.executemany(to_pg_sql(sql), [tuple(p) for p in seq])
        return _PgCursor(cur)

    def executescript(self, script):
        self._conn.execute(script)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


# ---------------------------------------------------------------- 共用

def get_db():
    if "db" not in g:
        if using_postgres():
            g.db = _PgConnection(current_app.config["DATABASE_URL"])
        else:
            g.db = sqlite3.connect(current_app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
            g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(e=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _insert_demo_users(db):
    db.executemany(
        "INSERT INTO users (username, password_hash, role, is_admin) VALUES (?, ?, ?, ?)",
        [(u, generate_password_hash(p), r, 1 if r == ROLE_STAFF else 0) for u, p, r in DEMO_USERS],
    )


ALL_TABLES = ("rate_limits", "notifications", "report_votes", "report_events", "report_photos",
              "reports", "users")

# 讓 Demo 職員 staff1 成為管理者（舊資料庫升級時也補上；已經有管理者就不動）
_PROMOTE_DEMO_ADMIN = ("UPDATE users SET is_admin = 1 WHERE username = 'staff1' AND role = 'staff'"
                       " AND NOT EXISTS (SELECT 1 FROM users WHERE is_admin = 1)")


def init_db():
    """建立資料表並放入示範帳號。注意：會清空既有資料。"""
    db = get_db()
    schema = "schema_pg.sql" if using_postgres() else "schema.sql"
    with current_app.open_resource(schema) as f:
        script = f.read().decode("utf-8")
    drops = " ".join(f"DROP TABLE IF EXISTS {t};" for t in ALL_TABLES)
    db.executescript(drops + "\n" + script)
    _insert_demo_users(db)
    db.commit()


# (資料表, 欄位, 新增欄位用的 SQL)：舊版本機資料庫缺少的欄位
_SQLITE_NEW_COLUMNS = [
    ("users", "email", "TEXT"),
    ("users", "email_verified", "INTEGER NOT NULL DEFAULT 1"),
    ("users", "is_admin", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "is_active", "INTEGER NOT NULL DEFAULT 1"),
    ("reports", "room", "TEXT"),
    ("reports", "priority", "TEXT NOT NULL DEFAULT 'Normal'"),
    ("reports", "assignee_id", "INTEGER REFERENCES users(id)"),
    ("reports", "anonymous", "INTEGER NOT NULL DEFAULT 0"),
    ("reports", "rating", "INTEGER"),
    ("reports", "rating_comment", "TEXT"),
    ("reports", "resolved_at", "TEXT"),
    ("report_photos", "event_id", "INTEGER"),
]


def _migrate_sqlite(db):
    """之前版本建立的本機資料庫：補上新欄位與新資料表，既有資料不動。"""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table, column, ddl in _SQLITE_NEW_COLUMNS:
        if table not in tables:
            continue  # 整張表不存在：下面執行 schema.sql 時會建立完整的表
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_email_unique ON users(email)")
    with current_app.open_resource("schema.sql") as f:
        db.executescript(f.read().decode("utf-8"))  # 只會建立還不存在的資料表
    db.execute("UPDATE reports SET resolved_at = updated_at"
               " WHERE status = 'Resolved' AND resolved_at IS NULL")
    db.execute(_PROMOTE_DEMO_ADMIN)
    db.commit()


# Demo 用的虛構報修（期末 Demo 與雲端部署時，讓列表和統計一打開就有資料）
# (標題, 大樓, 樓層/教室, 類別, 說明, 狀態, 處理說明, 優先級)
DEMO_REPORTS = [
    ("Projector not turning on", "Building A", "3F Room A305", "Equipment",
     "The projector shows no signal from the HDMI cable.", "Submitted", None, "Urgent"),
    ("Wi-Fi drops every few minutes", "Library", "2F reading area", "Wi-Fi/Network",
     "Connection to the campus Wi-Fi keeps dropping.", "In Progress", None, "Normal"),
    ("Broken chair in study room", "Student Center", "Study room 3", "Facility",
     "One chair has a cracked leg.", "Resolved", "Chair replaced by the facilities team.", "Low"),
    ("Water leaking from ceiling", "Dormitory 1", "4F hallway near room 412", "Facility",
     "Water drips from the ceiling after rain.", "Submitted", None, "Urgent"),
    ("Scoreboard display flickering", "Sports Hall", "Main court", "Equipment",
     "The scoreboard flickers during games.", "In Progress", None, "Normal"),
    ("Printer out of toner", "Building B", "B1 computer lab", "Equipment",
     "The printer prints blank pages.", "Resolved", "Toner cartridge replaced.", "Normal"),
]


def _insert_demo_reports(db):
    db.executemany(
        "INSERT INTO reports (title, location, room, category, description, status,"
        " resolution_note, priority) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        DEMO_REPORTS,
    )
    # 處理歷程：讓 Demo 的時間軸有內容（已處理的報修補上狀態變更紀錄）
    staff = db.execute("SELECT id FROM users WHERE username = 'staff1'").fetchone()
    staff_id = staff[0] if staff else None
    rows = db.execute("SELECT id, status, resolution_note FROM reports ORDER BY id").fetchall()
    for report_id, status, note in rows:
        if status in ("In Progress", "Resolved"):
            db.execute("INSERT INTO report_events (report_id, actor_id, kind, status)"
                       " VALUES (?, ?, 'status', 'In Progress')", (report_id, staff_id))
        if status == "Resolved":
            db.execute("INSERT INTO report_events (report_id, actor_id, kind, status, body)"
                       " VALUES (?, ?, 'status', 'Resolved', ?)", (report_id, staff_id, note))
            db.execute("UPDATE reports SET resolved_at = updated_at WHERE id = ?", (report_id,))


def seed_demo_reports():
    db = get_db()
    _insert_demo_reports(db)
    db.commit()


def ensure_db(app):
    """第一次啟動（例如剛部署到雲端）資料庫還是空的時候，自動建立資料表並放入 Demo 資料。

    已經有資料就只補上新欄位與新資料表，所以重新部署不會清掉任何報修。
    """
    with app.app_context():
        if not using_postgres(app):
            if not os.path.exists(app.config["DATABASE"]):
                init_db()
                seed_demo_reports()
            else:
                _migrate_sqlite(get_db())
            close_db()
            return
        db = get_db()
        # Vercel 可能同時啟動好幾台機器，用 advisory lock 確保只有一台在建表、放資料
        db.execute("SELECT pg_advisory_xact_lock(?)", (20261207,))
        with app.open_resource("schema_pg.sql") as f:
            db.executescript(f.read().decode("utf-8"))  # IF NOT EXISTS，不會清資料
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            _insert_demo_users(db)
            _insert_demo_reports(db)
        db.execute(_PROMOTE_DEMO_ADMIN)
        db.commit()
        close_db()


@click.command("init-db")
@click.option("--seed", is_flag=True, help="Also add fictional demo reports.")
def init_db_command(seed):
    """flask --app app init-db [--seed]"""
    init_db()
    if seed:
        seed_demo_reports()
    click.echo("Database initialised with demo accounts" + (" and demo reports." if seed else "."))


def init_app(app):
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
