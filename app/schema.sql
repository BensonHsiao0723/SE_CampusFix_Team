-- 本機（SQLite）用的資料表。用 IF NOT EXISTS：init_db 會先 DROP 再執行；ensure_db 在既有資料庫上執行也不會清資料。

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT    NOT NULL UNIQUE,
    password_hash  TEXT    NOT NULL,
    role           TEXT    NOT NULL CHECK (role IN ('student', 'staff')),
    email          TEXT    UNIQUE,                       -- 自行註冊的帳號才有；Demo 帳號為 NULL
    email_verified INTEGER NOT NULL DEFAULT 1            -- 註冊時寫 0，點了驗證信裡的連結才變 1
);

CREATE TABLE IF NOT EXISTS reports (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,  -- 唯一報修 ID（AUTOINCREMENT 不會重複使用已刪除的 ID）
    title           TEXT    NOT NULL,
    location        TEXT    NOT NULL,
    category        TEXT    NOT NULL,
    description     TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'Submitted'
                    CHECK (status IN ('Submitted', 'In Progress', 'Resolved')),
    resolution_note TEXT,
    created_by      INTEGER REFERENCES users(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 報修照片：直接存在資料庫裡（Vercel 的檔案系統是唯讀的，不能存成檔案）
CREATE TABLE IF NOT EXISTS report_photos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id  INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    mime       TEXT    NOT NULL,
    data       BLOB    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);
