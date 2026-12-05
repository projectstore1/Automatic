import os
import time
import hashlib
import requests
from bs4 import BeautifulSoup
from db import init_db, get_active_profiles, update_last_post

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "20"))  # প্রতি ২০ সেকেন্ড পরপর চেক

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


def send_telegram(chat_id: str, text: str):
    if not BOT_TOKEN:
        print("BOT_TOKEN সেট করা নেই!")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": False,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if not r.ok:
            print(f"Telegram error ({chat_id}): {r.text}")
    except Exception as e:
        print(f"Telegram request failed: {e}")


def fetch_latest_post(platform: str, profile_url: str):
    """
    এখানে প্ল্যাটফর্ম অনুযায়ী সর্বশেষ পোস্টের unique id, preview text এবং post link বের করা হয়।
    নোট: X এবং Binance Square অনেক সময় JS/Auth/Anti-bot চেক করে, তাই প্রোডাকশনে
    প্ল্যাটফর্মের API, RSS/Feed বা dedicated scraper endpoint অনুযায়ী এই ফাংশনটি কাস্টমাইজ করতে হবে।
    """
    try:
        res = requests.get(profile_url, headers=HEADERS, timeout=15)
        if res.status_code != 200:
            return None

        soup = BeautifulSoup(res.text, "html.parser")
        title_text = soup.title.string.strip() if soup.title and soup.title.string else ""

        # উদাহরণস্বরূপ পেজের কন্টেন্ট থেকে একটি হ্যাশ/আইডি তৈরি করা হচ্ছে
        snippet = " ".join(soup.get_text(" ", strip=True).split())[:220]
        raw_sig = f"{platform}:{profile_url}:{title_text}:{snippet}"
        post_id = hashlib.md5(raw_sig.encode("utf-8")).hexdigest()

        return {
            "post_id": post_id,
            "summary": snippet or title_text or "New activity detected",
            "url": profile_url,
        }
    except Exception as e:
        print(f"Error checking {profile_url}: {e}")
        return None


def run_worker():
    init_db()
    print("24/7 Profile Watcher started...")

    while True:
        profiles = get_active_profiles()
        for prof in profiles:
            latest = fetch_latest_post(prof["platform"], prof["profile_url"])
            if not latest:
                continue

            prev_id = prof["last_post_id"] or ""
            new_id = latest["post_id"]

            # প্রথমবার সেভ করার সময় baseline সেট করে রাখা হয় যেন পুরনো কন্টেন্টে স্প্যাম না হয়
            if not prev_id:
                update_last_post(prof["id"], new_id)
                print(f"Baseline set for {prof['profile_url']}")
                continue

            if new_id != prev_id:
                update_last_post(prof["id"], new_id)
                msg = (
                    f"🔔 New Post Detected!\n"
                    f"Platform: {prof['platform'].upper()}\n"
                    f"Profile: {prof['profile_url']}\n\n"
                    f"{latest['summary']}\n\n"
                    f"Link: {latest['url']}"
                )
                send_telegram(prof["chat_id"], msg)
                print(f"Sent alert for {prof['profile_url']}")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    run_worker()
  
