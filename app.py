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
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123").strip()
DEFAULT_CHANNEL_ID = os.getenv("DEFAULT_CHANNEL_ID", "-1001646081645").strip()
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "20"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


# ---------- Database ----------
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


def detect_platform(url: str) -> str:
    u = url.lower()
    if "x.com" in u or "twitter.com" in u:
        return "x"
    if "binance.com" in u and "square" in u:
        return "binance_square"
    return "link"


def add_profile(platform: str, profile_url: str, chat_id: str):
    conn = get_conn()
    cur = conn.cursor()
    now_iso = datetime.now(timezone.utc).isoformat()
    plat = (platform or detect_platform(profile_url)).strip().lower()
    cur.execute(
        """
        INSERT OR IGNORE INTO profiles (platform, profile_url, chat_id, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (plat, profile_url.strip(), chat_id.strip(), now_iso),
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
    cur.execute("UPDATE profiles SET last_post_id = ? WHERE id = ?", (post_id, profile_id))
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


# ---------- Telegram API ----------
def send_tg_raw(chat_id: str, text: str, disable_preview: bool = False):
    if not BOT_TOKEN:
        return False, "BOT_TOKEN সেট করা নেই"

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": str(chat_id).strip(),
        "text": text,
        "disable_web_page_preview": disable_preview,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        data = r.json() if r.content else {}
        if r.ok and data.get("ok"):
            return True, "OK"
        desc = data.get("description") or r.text or f"HTTP {r.status_code}"
        return False, desc
    except Exception as e:
        return False, str(e)


def send_telegram_link(chat_id: str, post_link: str) -> bool:
    ok, info = send_tg_raw(chat_id, post_link, disable_preview=False)
    if not ok:
        print(f"[Telegram Error] chat_id={chat_id} -> {info}")
    else:
        print(f"[Telegram Sent] chat_id={chat_id} -> {post_link}")
    return ok


# ---------- Link Extraction ----------
def extract_from_rss_or_json(text: str, base_url: str):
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

    try:
        data = json.loads(text)
        raw_str = json.dumps(data)
        urls = re.findall(r"https?://[^\s\"'<>]+", raw_str)
        for u in urls:
            if any(k in u for k in ("/status/", "/square/post/", "/feed/post/", "/post/")):
                clean_u = u.rstrip("\\").split("?")[0]
                return clean_u, clean_u
    except Exception:
        pass

    return None, None


def extract_post_link(platform: str, profile_url: str, html: str):
    feed_id, feed_url = extract_from_rss_or_json(html, profile_url)
    if feed_url:
        return feed_id, feed_url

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
            print(f"[Watcher] No link extracted from {profile_url}")
            return None

        return {"post_id": post_id or post_url, "post_url": post_url}
    except Exception as e:
        print(f"[Watcher] Fetch error for {profile_url}: {e}")
        return None


def background_watcher_loop():
    print("[Watcher] Started.")
    while True:
        try:
            for prof in get_active_profiles():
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
                    if send_telegram_link(prof["chat_id"], post_url):
                        update_last_post(prof["id"], new_id)
        except Exception as e:
            print(f"[Watcher] Loop error: {e}")

        time.sleep(CHECK_INTERVAL)


# ---------- Bot Commands ----------
def handle_bot_command(chat_id: str, text: str):
    parts = text.strip().split()
    if not parts:
        return

    cmd = parts[0].lower().split("@")[0]

    if cmd in ("/start", "/help"):
        msg = (
            "কমান্ড তালিকা:\n\n"
            "1) লিংক যোগ:\n"
            "/add <url> [channel_id]\n"
            "উদাহরণ: /add https://example.com/feed.xml -1001646081645\n\n"
            "2) চ্যানেলে টেস্ট লিংক পাঠানো:\n"
            "/test [channel_id]\n\n"
            "3) তালিকা দেখা:\n"
            "/list\n\n"
            "4) Toggle / Delete:\n"
            "/toggle <id>\n"
            "/del <id>"
        )
        send_tg_raw(chat_id, msg, disable_preview=True)

    elif cmd == "/add":
        if len(parts) < 2:
            send_tg_raw(chat_id, "লিখুন: /add <url> [channel_id]", disable_preview=True)
            return
        url = parts[1].strip()
        target_ch = parts[2].strip() if len(parts) >= 3 else DEFAULT_CHANNEL_ID
        if not url.startswith(("http://", "https://")):
            send_tg_raw(chat_id, "সঠিক http/https লিংক দিন।", disable_preview=True)
            return
        add_profile(detect_platform(url), url, target_ch)
        send_tg_raw(chat_id, f"সেভ হয়েছে:\nURL: {url}\nChannel: {target_ch}", disable_preview=True)

    elif cmd == "/test":
        target_ch = parts[1].strip() if len(parts) >= 2 else DEFAULT_CHANNEL_ID
        ok, info = send_tg_raw(target_ch, "https://example.com", disable_preview=False)
        send_tg_raw(chat_id, f"Test -> {target_ch}\nSuccess: {ok}\nResponse: {info}", disable_preview=True)

    elif cmd == "/list":
        rows = get_all_profiles()
        if not rows:
            send_tg_raw(chat_id, "কোনো প্রোফাইল নেই।", disable_preview=True)
            return
        lines = []
        for r in rows[:20]:
            st = "Active" if r["is_active"] else "Paused"
            lines.append(f"#{r['id']} [{st}] -> {r['chat_id']}\n{r['profile_url']}")
        send_tg_raw(chat_id, "\n\n".join(lines), disable_preview=True)

    elif cmd == "/toggle" and len(parts) >= 2 and parts[1].isdigit():
        toggle_profile(int(parts[1]))
        send_tg_raw(chat_id, f"#{parts[1]} আপডেট হয়েছে।", disable_preview=True)

    elif cmd == "/del" and len(parts) >= 2 and parts[1].isdigit():
        delete_profile(int(parts[1]))
        send_tg_raw(chat_id, f"#{parts[1]} ডিলিট হয়েছে।", disable_preview=True)


def telegram_bot_poller_loop():
    if not BOT_TOKEN:
        print("[BotPoller] BOT_TOKEN missing.")
        return

    print("[BotPoller] Started.")
    offset = None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"

    while True:
        try:
            params = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset
            r = requests.get(url, params=params, timeout=35)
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


# ---------- Start Services ----------
init_db()
_started = False
_lock = threading.Lock()


def start_services():
    global _started
    with _lock:
        if not _started:
            threading.Thread(target=background_watcher_loop, daemon=True).start()
            threading.Thread(target=telegram_bot_poller_loop, daemon=True).start()
            _started = True


start_services()


# ---------- Web Routes ----------
@app.route("/", methods=["GET", "POST"])
def admin():
    error = None
    if request.method == "POST":
        if request.form.get("password", "") != ADMIN_PASSWORD:
            error = "ভুল পাসওয়ার্ড!"
        else:
            platform = request.form.get("platform", "")
            profile_url = request.form.get("profile_url", "").strip()
            chat_id = (request.form.get("chat_id", "") or DEFAULT_CHANNEL_ID).strip()
            if profile_url and chat_id:
                add_profile(platform, profile_url, chat_id)
                return redirect(url_for("admin"))

    return render_template("admin.html", profiles=get_all_profiles(), error=error)


@app.route("/toggle/<int:profile_id>", methods=["POST"])
def toggle(profile_id):
    toggle_profile(profile_id)
    return redirect(url_for("admin"))


@app.route("/delete/<int:profile_id>", methods=["POST"])
def delete(profile_id):
    delete_profile(profile_id)
    return redirect(url_for("admin"))


if __name__ == "__main__":
    start_services()
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
    
