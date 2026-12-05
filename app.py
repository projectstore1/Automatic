import os
import re
import time
import json
import sqlite3
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from flask import Flask, render_template, request, redirect, url_for

app = Flask(__name__)

DB_PATH = "watcher.db"
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "").strip()  # ঐচ্ছিক: শুধু নিজের ID দিলে অন্য কেউ কমান্ড দিতে পারবে না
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
    now_iso = datetime.now(timezone.utc).isoformat()
    cur.execute(
        """
        INSERT OR IGNORE INTO profiles (platform, profile_url, chat_id, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (platform.strip().lower(), profile_url.strip(), chat_id.strip(), now_iso),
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


# ---------- Telegram Helper Functions ----------
def send_telegram_message(chat_id: str, text: str, disable_preview: bool = False):
    if not BOT_TOKEN or not chat_id or not text:
        print("BOT_TOKEN, chat_id বা text অনুপস্থিত!")
        return False

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": str(chat_id).strip(),
        "text": text,
        "disable_web_page_preview": disable_preview,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if not r.ok:
            print(f"Telegram sendMessage error ({chat_id}): {r.text}")
            return False
        return True
    except Exception as e:
        print(f"Telegram request failed: {e}")
        return False


# ---------- Link Extraction & Watcher ----------
def extract_from_rss_or_json(text: str, base_url: str):
    # RSS / Atom XML চেক
    try:
        root = ET.fromstring(text)
        for item in root.iter():
            if item.tag.endswith("item") or item.tag.endswith("entry"):
                link_val = None
                guid_val = None
                for child in item:
                    tag = child.tag.split("}")[-1].lower()
                    if tag == "link":
                        link_val = (child.text or child.attrib.get("href") or "").strip()
                    elif tag in ("guid", "id"):
                        guid_val = (child.text or "").strip()
                if link_val:
                    full_link = urljoin(base_url, link_val)
                    return guid_val or full_link, full_link
    except Exception:
        pass

    # JSON চেক (যদি কোনো JSON feed/endpoint হয়)
    try:
        data = json.loads(text)
        raw_str = json.dumps(data)
        urls = re.findall(r"https?://[^\s\"'<>]+", raw_str)
        for u in urls:
            if "/status/" in u or "/square/post/" in u or "/feed/post/" in u or "/post/" in u:
                clean_u = u.rstrip("\\").split("?")[0]
                return clean_u, clean_u
    except Exception:
        pass

    return None, None


def extract_post_link(platform: str, profile_url: str, html: str):
    feed_post_id, feed_post_url = extract_from_rss_or_json(html, profile_url)
    if feed_post_url:
        return feed_post_id, feed_post_url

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

    if unique_links:
        chosen = unique_links[0]
        match = re.search(r"/status/(\d+)|/post/([^/?#]+)", chosen)
        post_id = (match.group(1) or match.group(2)) if match else chosen
        return post_id, chosen

    return None, None


def fetch_latest_post_link(platform: str, profile_url: str):
    try:
        res = requests.get(profile_url, headers=HEADERS, timeout=15)
        if res.status_code != 200:
            print(f"[Watcher] HTTP {res.status_code} for {profile_url}")
            return None

        post_id, post_url = extract_post_link(platform, profile_url, res.text)
        if not post_url:
            print(f"[Watcher] No post link found in HTML for {profile_url}")
            return None

        return {
            "post_id": post_id or post_url,
            "post_url": post_url,
        }
    except Exception as e:
        print(f"[Watcher] Error checking {profile_url}: {e}")
        return None


def background_watcher_loop():
    print("[Watcher] 24/7 Link Watcher thread started.")
    while True:
        try:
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
                    print(f"[Watcher] Baseline set for {prof['profile_url']} -> {post_url}")
                    continue

                if new_id != prev_id:
                    update_last_post(prof["id"], new_id)
                    sent = send_telegram_message(prof["chat_id"], post_url, disable_preview=False)
                    print(f"[Watcher] New post sent={sent} to {prof['chat_id']}: {post_url}")
        except Exception as e:
            print(f"[Watcher] Loop error: {e}")

        time.sleep(CHECK_INTERVAL)


# ---------- Telegram Bot Command Poller (বট থেকেই লিংক যোগ/ম্যানেজ করা) ----------
def is_authorized_sender(chat_id: str) -> bool:
    if not ADMIN_CHAT_ID:
        return True
    return str(chat_id).strip() == str(ADMIN_CHAT_ID).strip()


def handle_bot_command(chat_id: str, text: str):
    if not is_authorized_sender(chat_id):
        send_telegram_message(chat_id, "আপনি এই বটের কমান্ড ব্যবহারের অনুমতিপ্রাপ্ত নন।")
        return

    parts = text.strip().split()
    if not parts:
        return

    cmd = parts[0].lower().split("@")[0]

    if cmd in ("/start", "/help"):
        help_text = (
            "🤖 Profile Watcher Bot Commands:\n\n"
            "1️⃣ লিংক যোগ করতে:\n"
            "/add <platform> <profile_url> <target_channel_id>\n"
            "উদাহরণ:\n"
            "/add x https://x.com/Abdullha647 -1001646081645\n"
            "/add binance_square https://www.binance.com/en/square/profile/user -1001646081645\n\n"
            "2️⃣ তালিকা দেখতে:\n"
            "/list\n\n"
            "3️⃣ Pause/Resume করতে:\n"
            "/toggle <id>\n\n"
            "4️⃣ ডিলিট করতে:\n"
            "/del <id>"
        )
        send_telegram_message(chat_id, help_text)

    elif cmd == "/add":
        if len(parts) < 4:
            send_telegram_message(
                chat_id,
                "সঠিক নিয়ম:\n/add <platform> <profile_url> <target_channel_id>\n\n"
                "উদাহরণ:\n/add x https://x.com/Abdullha647 -1001646081645",
            )
            return

        platform = parts[1].lower()
        profile_url = parts[2].strip()
        target_chat = parts[3].strip()

        if not profile_url.startswith(("http://", "https://")):
            send_telegram_message(chat_id, "Profile URL অবশ্যই http:// বা https:// দিয়ে শুরু হতে হবে।")
            return

        add_profile(platform, profile_url, target_chat)
        send_telegram_message(
            chat_id,
            f"✅ প্রোফাইল সেভ হয়েছে!\n"
            f"Platform: {platform}\n"
            f"Profile: {profile_url}\n"
            f"Channel: {target_chat}",
        )

    elif cmd == "/list":
        rows = get_all_profiles()
        if not rows:
            send_telegram_message(chat_id, "এখনো কোনো প্রোফাইল লিংক যুক্ত করা হয়নি।")
            return

        lines = ["📋 Saved Profiles:\n"]
        for r in rows[:20]:
            status = "Active" if r["is_active"] else "Paused"
            lines.append(
                f"ID: {r['id']} | {r['platform']} | {status}\n"
                f"URL: {r['profile_url']}\n"
                f"Channel: {r['chat_id']}"
            )
        send_telegram_message(chat_id, "\n\n".join(lines))

    elif cmd == "/toggle":
        if len(parts) < 2 or not parts[1].isdigit():
            send_telegram_message(chat_id, "ব্যবহার: /toggle <id>")
            return
        pid = int(parts[1])
        toggle_profile(pid)
        send_telegram_message(chat_id, f"🔄 ID #{pid} এর স্ট্যাটাস আপডেট করা হয়েছে।")

    elif cmd == "/del":
        if len(parts) < 2 or not parts[1].isdigit():
            send_telegram_message(chat_id, "ব্যবহার: /del <id>")
            return
        pid = int(parts[1])
        delete_profile(pid)
        send_telegram_message(chat_id, f"🗑️ ID #{pid} ডিলিট করা হয়েছে।")


def telegram_bot_poller_loop():
    if not BOT_TOKEN:
        print("[BotPoller] BOT_TOKEN সেট করা নেই, তাই Telegram কমান্ড লিসেনার চালু হয়নি।")
        return

    print("[BotPoller] Telegram command listener started.")
    offset = None
    base_url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"

    while True:
        try:
            params = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset

            r = requests.get(base_url, params=params, timeout=35)
            if r.ok:
                data = r.json()
                if data.get("ok"):
                    for upd in data.get("result", []):
                        offset = upd["update_id"] + 1
                        msg = upd.get("message") or upd.get("edited_message")
                        if not msg:
                            continue
                        chat_id = str(msg["chat"]["id"])
                        text = msg.get("text", "")
                        if text.startswith("/"):
                            handle_bot_command(chat_id, text)
        except Exception as e:
            print(f"[BotPoller] Error: {e}")
            time.sleep(5)


# ---------- Start DB & Background Threads ----------
init_db()
threads_started = False
threads_lock = threading.Lock()


def start_background_services():
    global threads_started
    with threads_lock:
        if not threads_started:
            t1 = threading.Thread(target=background_watcher_loop, daemon=True)
            t2 = threading.Thread(target=telegram_bot_poller_loop, daemon=True)
            t1.start()
            t2.start()
            threads_started = True


start_background_services()


# ---------- Web Admin Routes ----------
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
    start_background_services()
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
    
