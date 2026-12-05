import sqlite3
from datetime import datetime

DB_PATH = "watcher.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            profile_url TEXT NOT NULL UNIQUE,
            chat_id TEXT NOT NULL,
            last_post_id TEXT DEFAULT '',
            is_active INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def add_profile(platform: str, profile_url: str, chat_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR IGNORE INTO profiles (platform, profile_url, chat_id, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (platform.strip().lower(), profile_url.strip(), chat_id.strip(), datetime.utcnow().isoformat()),
    )
    conn.commit()
    conn.close()


def get_all_profiles():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM profiles ORDER BY id DESC")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_active_profiles():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM profiles WHERE is_active = 1")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def update_last_post(profile_id: int, post_id: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE profiles SET last_post_id = ? WHERE id = ?",
        (post_id, profile_id),
    )
    conn.commit()
    conn.close()


def toggle_profile(profile_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE profiles SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END WHERE id = ?",
        (profile_id,),
    )
    conn.commit()
    conn.close()


def delete_profile(profile_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
    conn.commit()
    conn.close()
