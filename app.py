import os
import threading
from flask import Flask, render_template, request, redirect, url_for
from db import init_db, add_profile, get_all_profiles, toggle_profile, delete_profile
from worker import run_worker

app = Flask(__name__)
init_db()

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")

# ব্যাকগ্রাউন্ডে ২৪/৭ ওয়ার্কার থ্রেড শুরু করা
worker_started = False
worker_lock = threading.Lock()


def start_background_worker():
    global worker_started
    with worker_lock:
        if not worker_started:
            t = threading.Thread(target=run_worker, daemon=True)
            t.start()
            worker_started = True


start_background_worker()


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
    start_background_worker()
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
    
