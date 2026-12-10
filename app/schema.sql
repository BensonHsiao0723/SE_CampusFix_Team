-- 本機（SQLite）用的資料表。用 IF NOT EXISTS：init_db 會先 DROP 再執行；
-- 既有資料庫由 db.py 的 _migrate_sqlite() 補上新欄位，不會清資料。

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT    NOT NULL UNIQUE,
    password_hash  TEXT    NOT NULL,
    role           TEXT    NOT NULL CHECK (role IN ('student', 'staff')),
    email          TEXT    UNIQUE,                       -- 自行註冊的帳號才有；Demo 帳號為 NULL
    email_verified INTEGER NOT NULL DEFAULT 1,           -- 註冊時寫 0，點了驗證信裡的連結才變 1
    is_admin       INTEGER NOT NULL DEFAULT 0,           -- 管理者：可以建立職員帳號、調整角色
    is_active      INTEGER NOT NULL DEFAULT 1            -- 停用的帳號不能登入
);

CREATE TABLE IF NOT EXISTS reports (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,  -- 唯一報修 ID（AUTOINCREMENT 不會重複使用已刪除的 ID）
    title           TEXT    NOT NULL,
    location        TEXT    NOT NULL,                    -- 大樓（固定清單）
    room            TEXT,                                -- 樓層／教室，自由填寫，例如 "3F Room 301"
    category        TEXT    NOT NULL,
    description     TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'Submitted'
                    CHECK (status IN ('Submitted', 'In Progress', 'Resolved')),
    priority        TEXT    NOT NULL DEFAULT 'Normal',   -- Urgent / Normal / Low（職員設定）
    assignee_id     INTEGER REFERENCES users(id),        -- 負責的職員
    anonymous       INTEGER NOT NULL DEFAULT 0,          -- 匿名報修：職員看不到報修人
    resolution_note TEXT,
    rating          INTEGER,                             -- 結案後報修人給的 1～5 星
    rating_comment  TEXT,
    resolved_at     TEXT,                                -- 最近一次改成 Resolved 的時間（算處理天數）
    created_by      INTEGER REFERENCES users(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 報修照片：直接存在資料庫裡（Vercel 的檔案系統是唯讀的，不能存成檔案）
-- event_id 為 NULL 是送出報修時附的照片；有值是留言時補的照片
CREATE TABLE IF NOT EXISTS report_photos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id  INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    event_id   INTEGER,
    mime       TEXT    NOT NULL,
    data       BLOB    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 處理歷程：狀態變更、留言、內部備註、指派、優先級、評分、重新開啟……
CREATE TABLE IF NOT EXISTS report_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id  INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    actor_id   INTEGER REFERENCES users(id),
    kind       TEXT    NOT NULL,
    status     TEXT,
    body       TEXT,
    internal   INTEGER NOT NULL DEFAULT 0,               -- 1 = 職員內部備註，學生看不到
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 「我也遇到」：每人每筆報修只能按一次
CREATE TABLE IF NOT EXISTS report_votes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id  INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (report_id, user_id)
);

-- 站內通知（導覽列的鈴鐺）
CREATE TABLE IF NOT EXISTS notifications (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    report_id  INTEGER REFERENCES reports(id) ON DELETE CASCADE,
    kind       TEXT    NOT NULL,
    status     TEXT,
    is_read    INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 防暴力破解與防濫用（登入失敗、寄信次數）；ts 是 Unix 秒數
CREATE TABLE IF NOT EXISTS rate_limits (
    id  INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT    NOT NULL,
    ts  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS rate_limits_key ON rate_limits (key, ts);
CREATE INDEX IF NOT EXISTS report_events_report ON report_events (report_id, id);
CREATE INDEX IF NOT EXISTS notifications_user ON notifications (user_id, is_read);
