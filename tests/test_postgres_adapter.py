"""雲端部署（Vercel + Neon Postgres）轉接層的測試：不需要真的 Postgres，只檢查 SQL 轉換與資料列行為。"""
import os

from app import create_app
from app.db import _PgRow, to_pg_sql


def test_placeholders_and_literal_percent():
    assert to_pg_sql("SELECT * FROM reports WHERE id = ?") == "SELECT * FROM reports WHERE id = %s"
    # SQL 字串裡原本的 % 要跳脫，否則 psycopg 會當成參數
    assert to_pg_sql("SELECT '100%' WHERE a = ?") == "SELECT '100%%' WHERE a = %s"


def test_search_stays_case_insensitive():
    sql = to_pg_sql("(title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\')")
    assert sql == "(title ILIKE %s ESCAPE '\\' OR description ILIKE %s ESCAPE '\\')"


def test_localtime_becomes_taiwan_time():
    sql = to_pg_sql("UPDATE reports SET updated_at = datetime('now', 'localtime') WHERE id = ?")
    assert "Asia/Taipei" in sql and "datetime(" not in sql and sql.endswith("WHERE id = %s")


def test_row_behaves_like_sqlite_row():
    row = _PgRow(["id", "title"], (7, "Lamp broken"))
    assert row["title"] == "Lamp broken" and row[0] == 7
    assert dict(row) == {"id": 7, "title": "Lamp broken"}
    assert list(row) == [7, "Lamp broken"] and len(row) == 2


def test_tests_never_use_cloud_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.sqlite")})
    assert app.config["DATABASE_URL"] == ""


def test_secret_key_is_not_demo_value_in_cloud(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    from app import _secret_key
    assert _secret_key("postgresql://u:p@host/db") != "dev-only-change-me"
    assert _secret_key("") == "dev-only-change-me"
    assert os.environ.get("SECRET_KEY") is None
