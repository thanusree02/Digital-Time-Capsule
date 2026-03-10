import os, json, mimetypes, ssl, smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
from werkzeug.utils import secure_filename

# -------------------------------------------------
#  Load Gmail credentials from .env
# -------------------------------------------------
load_dotenv()
EMAIL_USER = os.getenv("EMAIL_USER")
EMAIL_PASS = os.getenv("EMAIL_PASS")

# -------------------------------------------------
#  App folders / data
# -------------------------------------------------
APP_ROOT = Path(__file__).parent.resolve()
UPLOAD_FOLDER = APP_ROOT / "uploads"
IMAGE_FOLDER = UPLOAD_FOLDER / "images"
VIDEO_FOLDER = UPLOAD_FOLDER / "videos"
AUDIO_FOLDER = UPLOAD_FOLDER / "audio"
DATA_FILE = APP_ROOT / "dataset.json"

for p in (IMAGE_FOLDER, VIDEO_FOLDER, AUDIO_FOLDER):
    p.mkdir(parents=True, exist_ok=True)
if not DATA_FILE.exists():
    DATA_FILE.write_text("[]", encoding="utf-8")


def load_data():
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_data(data):
    DATA_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# -------------------------------------------------
#  Email helper
# -------------------------------------------------
def send_email_with_attachments(to_email, subject, body, attachment_paths):
    if not EMAIL_USER or not EMAIL_PASS:
        print("⚠️ EMAIL_USER or EMAIL_PASS missing.")
        return False
    msg = EmailMessage()
    msg["From"] = EMAIL_USER
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    for path in attachment_paths or []:
        try:
            path = Path(path)
            if not path.exists():
                continue
            ctype, _ = mimetypes.guess_type(str(path))
            maintype, subtype = (ctype.split("/", 1) if ctype else ("application", "octet-stream"))
            with path.open("rb") as f:
                msg.add_attachment(f.read(), maintype=maintype, subtype=subtype, filename=path.name)
        except Exception as ex:
            print("Attachment error:", ex)

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as smtp:
            smtp.login(EMAIL_USER, EMAIL_PASS)
            smtp.send_message(msg)
        print(f"📧 Sent email to {to_email}")
        return True
    except Exception as e:
        print("Email send failed:", e)
        return False


# -------------------------------------------------
#  Background unlock checker
# -------------------------------------------------
def parse_iso_to_utc(iso_str):
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        try:
            dt = datetime.fromisoformat(iso_str + "T00:00:00")
            return dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None


def check_unlocks():
    data = load_data()
    now = datetime.now(timezone.utc)
    changed = False
    for cap in data:
        try:
            if cap.get("emailed") or not cap.get("sendEmail") or not cap.get("email"):
                continue
            unlock_iso = cap.get("unlock")
            dt = parse_iso_to_utc(unlock_iso)
            if dt and now >= dt:
                attachments = [f.get("path") for f in cap.get("files", []) if f.get("path")]
                subject = f'⏳ Your Time Capsule "{cap.get("title","Capsule")}" is unlocked'
                body = f"""Hello,

Your time capsule "{cap.get("title","")}" has unlocked.

Message:
{cap.get("message","")}

— Digital Time Capsule
"""
                ok = send_email_with_attachments(cap["email"], subject, body, attachments)
                cap["emailed"] = ok
                cap["emailed_at"] = datetime.now(timezone.utc).isoformat()
                changed = True
        except Exception as ex:
            print("unlock-check error:", ex)
    if changed:
        save_data(data)


# -------------------------------------------------
#  Flask routes
# -------------------------------------------------
app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": "*"}})

ALLOWED_IMG = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
ALLOWED_VIDEO = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
ALLOWED_AUDIO = {".mp3", ".wav", ".m4a", ".ogg"}


def is_image(name): return Path(name).suffix.lower() in ALLOWED_IMG
def is_video(name): return Path(name).suffix.lower() in ALLOWED_VIDEO
def is_audio(name): return Path(name).suffix.lower() in ALLOWED_AUDIO


@app.route("/")
def index():
    return jsonify({"status": "ok", "message": "Digital Time Capsule backend running"})


@app.route("/upload", methods=["POST"])
def upload_capsule():
    try:
        form = request.form
        title = form.get("title", "Untitled")
        message = form.get("message", "")
        privacy = form.get("privacy", "private")
        unlock = form.get("unlockDate") or form.get("unlock")
        email = form.get("email") or ""
        sendEmail = form.get("sendEmail", "no").lower() == "yes"
        lat, lng = form.get("lat"), form.get("lng")
        group_id = form.get("group_id")
        contributor = form.get("contributor") or ""

        files = request.files.getlist("files")
        saved_files = []
        for f in files:
            if not f or f.filename == "":
                continue
            filename = secure_filename(f.filename)
            ts = int(datetime.now().timestamp())
            filename = f"{ts}_{filename}"
            if is_image(filename):
                dest, folder = IMAGE_FOLDER / filename, "images"
            elif is_video(filename):
                dest, folder = VIDEO_FOLDER / filename, "videos"
            elif is_audio(filename):
                dest, folder = AUDIO_FOLDER / filename, "audio"
            else:
                dest, folder = UPLOAD_FOLDER / filename, "uploads"
            f.save(str(dest))
            saved_files.append({"name": filename, "path": str(dest), "folder": folder})

        data = load_data()

        if group_id:
            for cap in data:
                if str(cap.get("group_id")) == str(group_id):
                    cap.setdefault("files", []).extend(saved_files)
                    if message:
                        entry = f"\n\n---\nFrom {contributor or 'Collaborator'} at {datetime.now(timezone.utc).isoformat()}:\n{message}"
                        cap["message"] = (cap.get("message", "") or "") + entry
                    if lat and lng:
                        cap["lat"], cap["lng"] = lat, lng
                    save_data(data)
                    return jsonify({"status": "success", "capsule": cap}), 200

        new_group_id = group_id or str(int(datetime.now().timestamp()))
        capsule = {
            "id": int(datetime.now().timestamp() * 1000),
            "group_id": new_group_id,
            "title": title,
            "message": message,
            "privacy": privacy,
            "unlock": unlock,
            "email": email,
            "sendEmail": sendEmail,
            "lat": lat,
            "lng": lng,
            "contributor": contributor,
            "files": saved_files,
            "emailed": False,
            "created_at": datetime.now(timezone.utc).isoformat()
        }

        data.append(capsule)
        save_data(data)
        return jsonify({"status": "success", "capsule": capsule}), 200

    except Exception as e:
        app.logger.exception("Upload failed")
        return jsonify({"status": "error", "error": str(e)}), 500


@app.route("/capsules", methods=["GET"])
def list_capsules():
    return jsonify(load_data())


@app.route("/gallery", methods=["GET"])
def gallery_unlocked():
    now = datetime.now(timezone.utc)
    out = []
    for c in load_data():
        dt = parse_iso_to_utc(c.get("unlock", ""))
        if dt and now >= dt:
            out.append(c)
    return jsonify(out)


@app.route("/media/<string:folder>/<path:filename>", methods=["GET"])
def serve_media(folder, filename):
    if folder not in ("images", "videos", "audio", "uploads"):
        return jsonify({"error": "invalid folder"}), 400
    dir_map = {
        "images": str(IMAGE_FOLDER),
        "videos": str(VIDEO_FOLDER),
        "audio": str(AUDIO_FOLDER),
        "uploads": str(UPLOAD_FOLDER)
    }
    return send_from_directory(dir_map[folder], filename)


# -------------------------------------------------
#  Scheduler & Run
# -------------------------------------------------
scheduler = BackgroundScheduler(daemon=True)
scheduler.add_job(check_unlocks, "interval", minutes=1)
scheduler.start()

if __name__ == "__main__":
    port = int(os.getenv("PORT", 5000))
    debug = bool(int(os.getenv("FLASK_DEBUG", "1")))
    app.run(host="0.0.0.0", port=port, debug=debug)
