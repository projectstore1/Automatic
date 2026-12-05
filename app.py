import os
import re
import time
import sqlite3
import threading
from datetime import datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from flask import Flask, render_template, request, redirect, url_for

app = Flask(__name__)

DB_PATH = "watcher.db"
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "20"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


# ---------- Database Functions ----------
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


# ---------- Watcher & Telegram Functions ----------
def send_telegram_link(chat_id: str, post_link: str):
    if not BOT_TOKEN or not post_link:
        print("BOT_TOKEN বা post_link পাওয়া যায়নি!")
        return

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": post_link,
        "disable_web_page_preview": False,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if not r.ok:
            print(f"Telegram error ({chat_id}): {r.text}")
    except Exception as e:
        print(f"Telegram request failed: {e}")


def extract_post_link(platform: str, profile_url: str, html: str):
    soup = BeautifulSoup(html, "html.parser")
    candidates = []

    for a in soup.find_all("a", href=True):
        href = urljoin(profile_url, a["href"].strip())

        if platform == "x":
            if re.search(r"https?://(x|twitter)\.com/[^/]+/status/\d+", href):
                clean_link = re.sub(r"https?://twitter\.com", "https://x.com", href.split("?")[0])
                candidates.append(clean_link)

        elif platform == "binance_square":
            if "binance.com" in href and ("/square/post/" in href or "/feed/post/" in href):
                candidates.append(href.split("?")[0])

        else:
            if href != profile_url and href.startswith("http"):
                candidates.append(href.split("?")[0])

    seen = set()
    unique_links = []
    for link in candidates:
        if link not in seen:
            seen.add(link)
            unique_links.append(link)

    return unique_links[0] if unique_links else None


def fetch_latest_post_link(platform: str, profile_url: str):
    try:
        res = requests.get(profile_url, headers=HEADERS, timeout=15)
        if res.status_code != 200:
            return None

        post_link = extract_post_link(platform, profile_url, res.text)
        if not post_link:
            return None

        match = re.search(r"/status/(\d+)|/post/([^/?#]+)", post_link)
        post_id = (match.group(1) or match.group(2)) if match else post_link

        return {
            "post_id": post_id,
            "post_url": post_link,
        }
    except Exception as e:
        print(f"Error checking {profile_url}: {e}")
        return None


def background_watcher_loop():
    print("Background Link Watcher started inside app.py...")
    while True:
        profiles = get_active_profiles()
        for prof in profiles:
            latest = fetch_latest_post_link(prof["platform"], prof["profile_url"])
            if not latest:
                continue

            prev_id = prof["last_post_id"] or ""
            new_id = latest["post_id"]
            post_url = latest["post_url"]

            if not prev_id:
                update_last_post(prof["id"], new_id)
                print(f"Baseline set for {prof['profile_url']}: {post_url}")
                continue

            if new_id != prev_id:
                update_last_post(prof["id"], new_id)
                send_telegram_link(prof["chat_id"], post_url)
                print(f"Posted link to {prof['chat_id']}: {post_url}")

        time.sleep(CHECK_INTERVAL)


# ---------- Start DB & Background Thread ----------
init_db()
watcher_started = False
watcher_lock = threading.Lock()


def start_watcher():
    global watcher_started
    with watcher_lock:
        if not watcher_started:
            t = threading.Thread(target=background_watcher_loop, daemon=True)
            t.start()
            watcher_started = True


start_watcher()


# ---------- Admin Panel Routes ----------
@app.route("/", methods=["GET", "POST"])
def admin():
    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        if password != ADMIN_PASSWORD:
            error = "ভুল Admin Password!"
        else:
            platform = request.form.get("platform", "other")
            profile_url = request.form.get("profile_url", "")
            chat_id = request.form.get("chat_id", "")
            if profile_url and chat_id:
                add_profile(platform, profile_url, chat_id)
                return redirect(url_for("admin"))

    profiles = get_all_profiles()
    return render_template("admin.html", profiles=profiles, error=error)


@app.route("/toggle/<int:profile_id>", methods=["POST"])
def toggle(profile_id):
    toggle_profile(profile_id)
    return redirect(url_for("admin"))


@app.route("/delete/<int:profile_id>", methods=["POST"])
def delete(profile_id):
    delete_profile(profile_id)
    return redirect(url_for("admin"))


if __name__ == "__main__":
    start_watcher()
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
    
