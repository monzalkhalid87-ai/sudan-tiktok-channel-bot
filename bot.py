import json
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
import requests
import yt_dlp

# ==========================================
# 1. المتغيرات والإعدادات (عدّل من هنا مباشرة أو عبر GitHub Secrets)
# ==========================================
CHANNEL_ID = os.getenv("WHATSAPP_CHANNEL_ID", "YOUR_CHANNEL_ID")
WA_BRIDGE_URL = os.getenv("WA_BRIDGE_URL", "http://127.0.0.1:3000")
WA_BRIDGE_TOKEN = os.getenv("WA_BRIDGE_TOKEN", "")

WEBHOOK_HOST = os.getenv("WEBHOOK_HOST", "0.0.0.0")
WEBHOOK_PORT = int(os.getenv("WEBHOOK_PORT", "8000"))

# رقمك/الأرقام المصرح لها بإرسال الروابط الفورية (بصيغة دولية بدون +)
ADMIN_NUMBERS = [
    n.strip().lstrip("249963240139")
    for n in os.getenv("ADMIN_NUMBERS", "249XXXXXXXXX").split(",")
    if n.strip()
]

# كلمات ووسوم البحث التلقائي في تيك توك (خارجات + لقطات بارزة + ترند)
SEARCH_QUERIES = [
    q.strip()
    for q in os.getenv(
        "SEARCH_QUERIES",
        "خارجات سودانية,لقطات بارزة سودانية,ترند السودان ضحك,#خارجات_سودانية,#ترند_السودان",
    ).split(",")
    if q.strip()
]
RESULTS_PER_QUERY = int(os.getenv("RESULTS_PER_QUERY", "8"))

# إعدادات القص بالثواني
CLIP_START_SEC = int(os.getenv("CLIP_START_SEC", "5"))
CLIP_DURATION_SEC = int(os.getenv("CLIP_DURATION_SEC", "6"))

# إعدادات الشعار الصغير أسفل الملصق
WATERMARK_TEXT = os.getenv("WATERMARK_TEXT", "@SudanFunClip")
WATERMARK_FONT_SIZE = int(os.getenv("WATERMARK_FONT_SIZE", "18"))

# النص المخصص المرتبط باللقطة (يظهر عند الضغط / التفاصيل)
TAP_TEXT = os.getenv("TAP_TEXT", "خارجة سودانية ترند 🔥😂 اضغط وشوف التفاصيل")

# جدولة النشر التلقائي كل 30 دقيقة
AUTO_POST_INTERVAL_MINUTES = int(os.getenv("AUTO_POST_INTERVAL_MINUTES", "30"))

# مسارات التخزين والسجلات
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STORAGE_DIR = os.path.join(BASE_DIR, "storage")
RAW_VIDEOS_DIR = os.path.join(STORAGE_DIR, "raw")
READY_STICKERS_DIR = os.path.join(STORAGE_DIR, "ready")
AUTO_QUEUE_FILE = os.path.join(STORAGE_DIR, "auto_queue.json")
SEEN_URLS_FILE = os.path.join(STORAGE_DIR, "seen_tiktok_urls.json")
SENT_LOG_FILE = os.path.join(STORAGE_DIR, "sent_history.json")

# ==========================================
# 2. الأدوات المساعدة وإدارة الملفات
# ==========================================
FILE_LOCK = threading.Lock()
STOP_EVENT = threading.Event()
URL_REGEX = re.compile(r"https?://\S+")


def load_json_safe(path: str, default):
    with FILE_LOCK:
        if not os.path.exists(path):
            return default
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)


def save_json_safe(path: str, data):
    with FILE_LOCK:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)


def ensure_storage():
    os.makedirs(STORAGE_DIR, exist_ok=True)
    os.makedirs(RAW_VIDEOS_DIR, exist_ok=True)
    os.makedirs(READY_STICKERS_DIR, exist_ok=True)
    for path in (AUTO_QUEUE_FILE, SEEN_URLS_FILE, SENT_LOG_FILE):
        if not os.path.exists(path):
            save_json_safe(path, [])


def extract_first_url(text: str) -> str | None:
    if not text:
        return None
    match = URL_REGEX.search(text.strip())
    if not match:
        return None
    url = match.group(0).strip(").,]>\"'")
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return url
    return None


def escape_drawtext(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("%", "\\%")
    )


# ==========================================
# 3. البحث في تيك توك عن الخارجات واللقطات البارزة الترند
# ==========================================
def discover_trending_tiktok_highlights() -> int:
    """
    يبحث في تيك توك عن الخارجات واللقطات البارزة الترند، يرتبها حسب الأعلى مشاهدة/تفاعلاً،
    ويضيف الجديدة فقط إلى قائمة الانتظار auto_queue.json دون تكرار.
    """
    seen_urls = set(load_json_safe(SEEN_URLS_FILE, []))
    queue = load_json_safe(AUTO_QUEUE_FILE, [])
    queued_urls = {item.get("url") for item in queue if isinstance(item, dict)}

    found_candidates = []

    for query in SEARCH_QUERIES:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        search_target = f"tiktoksearch{RESULTS_PER_QUERY}:{query}"

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(search_target, download=False)
                entries = info.get("entries") or [] if isinstance(info, dict) else []

                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    url = entry.get("url") or entry.get("webpage_url")
                    if not url or url in seen_urls or url in queued_urls:
                        continue

                    score = (entry.get("view_count") or 0) + (entry.get("like_count") or 0) * 10
                    found_candidates.append({
                        "url": url,
                        "title": entry.get("title") or "لقطة سودانية ترند",
                        "query": query,
                        "score": score,
                        "tap_text": TAP_TEXT,
                        "discovered_at": time.time(),
                    })
                    queued_urls.add(url)
        except Exception as exc:
            print(f"[TIKTOK_SEARCH_ERROR] '{query}': {exc}", flush=True)

        time.sleep(1.5)

    # ترتيب النتائج حسب الأعلى ترنداً/مشاهدة
    found_candidates.sort(key=lambda x: x.get("score", 0), reverse=True)

    if found_candidates:
        queue.extend(found_candidates)
        save_json_safe(AUTO_QUEUE_FILE, queue)

    return len(found_candidates)


# ==========================================
# 4. تحميل الفيديو وقصه بالثواني وإضافة الشعار الصغير
# ==========================================
def download_video(video_url: str, job_id: str) -> str:
    out_template = os.path.join(RAW_VIDEOS_DIR, f"{job_id}.%(ext)s")
    ydl_opts = {
        "outtmpl": out_template,
        "format": "mp4/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(video_url, download=True)
        downloaded = ydl.prepare_filename(info)

    if os.path.exists(downloaded):
        return downloaded

    base_no_ext = os.path.splitext(downloaded)[0]
    if os.path.exists(base_no_ext + ".mp4"):
        return base_no_ext + ".mp4"

    raise FileNotFoundError(f"تعذر العثور على الفيديو المحمّل: {video_url}")


def build_sound_sticker_clip(
    input_video_path: str,
    output_media_path: str,
    start_sec: int = CLIP_START_SEC,
    duration_sec: int = CLIP_DURATION_SEC,
    watermark: str = WATERMARK_TEXT,
) -> str:
    os.makedirs(os.path.dirname(output_media_path), exist_ok=True)
    safe_text = escape_drawtext(watermark)

    vf_filter = (
        f"scale=512:512:force_original_aspect_ratio=decrease,"
        f"pad=512:512:(ow-iw)/2:(oh-ih)/2:color=black@0,"
        f"drawtext=text='{safe_text}':"
        f"fontsize={WATERMARK_FONT_SIZE}:"
        f"fontcolor=white@0.9:"
        f"box=1:boxcolor=black@0.45:boxborderw=4:"
        f"x=(w-text_w)/2:y=h-th-12"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-ss", str(max(0, start_sec)),
        "-t", str(max(1, duration_sec)),
        "-i", input_video_path,
        "-vf", vf_filter,
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        output_media_path,
    ]
    subprocess.run(cmd, check=True)
    return output_media_path


def prepare_sticker_from_url(video_url: str, custom_tap_text: str | None = None) -> dict:
    job_id = f"clip_{int(time.time() * 1000)}"
    raw_path = None
    try:
        raw_path = download_video(video_url, job_id)
        ready_path = os.path.join(READY_STICKERS_DIR, f"{job_id}.mp4")
        build_sound_sticker_clip(raw_path, ready_path)
        return {
            "id": job_id,
            "source_url": video_url,
            "media_path": ready_path,
            "watermark": WATERMARK_TEXT,
            "tap_text": custom_tap_text or TAP_TEXT,
            "created_at": time.time(),
        }
    finally:
        if raw_path and os.path.exists(raw_path):
            try:
                os.remove(raw_path)
            except OSError:
                pass


# ==========================================
# 5. النشر في قناة واتساب + مسار 30 دقيقة + مسار الرابط الفوري
# ==========================================
def mark_url_as_seen(url: str):
    if not url:
        return
    seen = load_json_safe(SEEN_URLS_FILE, [])
    if url not in seen:
        seen.append(url)
        save_json_safe(SEEN_URLS_FILE, seen)


def publish_to_whatsapp_channel(item: dict, source_type: str) -> dict:
    payload = {
        "channel_id": CHANNEL_ID,
        "media_path": item["media_path"],
        "tap_text": item.get("tap_text", TAP_TEXT),
        "watermark": item.get("watermark", WATERMARK_TEXT),
        "as_sound_sticker": True,
        "source_type": source_type,
    }
    headers = {"Content-Type": "application/json"}
    if WA_BRIDGE_TOKEN:
        headers["Authorization"] = f"Bearer {WA_BRIDGE_TOKEN}"

    resp = requests.post(
        f"{WA_BRIDGE_URL.rstrip('/')}/send-channel-sound-sticker",
        json=payload,
        headers=headers,
        timeout=30,
    )
    resp.raise_for_status()
    result = resp.json() if resp.content else {"status": "sent"}

    mark_url_as_seen(item.get("source_url", ""))

    history = load_json_safe(SENT_LOG_FILE, [])
    history.append({
        "id": item.get("id"),
        "channel_id": CHANNEL_ID,
        "source_type": source_type,
        "source_url": item.get("source_url"),
        "media_path": item.get("media_path"),
        "tap_text": item.get("tap_text"),
        "published_at": time.time(),
        "bridge_response": result,
    })
    save_json_safe(SENT_LOG_FILE, history)
    return result


def run_single_auto_30m_cycle() -> dict:
    """
    دورة واحدة للنشر التلقائي كل 30 دقيقة:
    إذا كانت قائمة الانتظار فارغة، يبحث في تيك توك تلقائياً عن خارجات ولقطات بارزة ترند،
    ثم يأخذ أعلى فيديو، يصنع له ملصقاً بصوت، وينشره في قناة الواتساب.
    """
    queue = load_json_safe(AUTO_QUEUE_FILE, [])
    if not queue:
        added = discover_trending_tiktok_highlights()
        print(f"[TIKTOK_DISCOVERY] تمت إضافة {added} مقطع ترند جديد.", flush=True)
        queue = load_json_safe(AUTO_QUEUE_FILE, [])

    if not queue:
        return {"ok": False, "reason": "لا توجد مقاطع ترند جديدة حالياً"}

    next_item = queue.pop(0)
    save_json_safe(AUTO_QUEUE_FILE, queue)

    if "media_path" not in next_item and next_item.get("url"):
        prepared = prepare_sticker_from_url(
            next_item["url"],
            custom_tap_text=next_item.get("tap_text"),
        )
    else:
        prepared = next_item

    res = publish_to_whatsapp_channel(prepared, source_type="auto_30m_trending")
    return {"ok": True, "item": prepared, "bridge_response": res}


def auto_30min_worker():
    """
    خيط مستقل يعمل كل 30 دقيقة دون توقف ولا يتأثر بالروابط الفورية من رقمك.
    """
    interval_seconds = max(60, AUTO_POST_INTERVAL_MINUTES * 60)
    while not STOP_EVENT.is_set():
        if STOP_EVENT.wait(interval_seconds):
            break
        try:
            res = run_single_auto_30m_cycle()
            print(f"[AUTO_30M_CYCLE] {res}", flush=True)
        except Exception as exc:
            print(f"[AUTO_30M_ERROR] {exc}", flush=True)


def process_manual_link_request(sender: str, message_text: str) -> dict:
    """
    مسار فوري: يستقبل رابط الفيديو من رقمك ويصنع ملخصه وينشره في القناة فوراً
    دون التأثير على مؤقت الـ 30 دقيقة.
    """
    clean_sender = str(sender or "").lstrip("+").strip()
    allowed = [n.lstrip("+").strip() for n in ADMIN_NUMBERS]
    if clean_sender not in allowed:
        return {"ok": False, "error": "رقم غير مصرح له"}

    video_url = extract_first_url(message_text or "")
    if not video_url:
        return {"ok": False, "error": "لم يتم العثور على رابط فيديو صالح"}

    item = prepare_sticker_from_url(video_url)
    bridge_res = publish_to_whatsapp_channel(item, source_type="manual_link")
    return {"ok": True, "item": item, "bridge_response": bridge_res}


class WebhookHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/webhook/whatsapp":
            self.send_response(404)
            self.end_headers()
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length)

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"ok":false,"error":"Invalid JSON"}')
            return

        sender = data.get("sender") or data.get("from") or ""
        text = data.get("body") or data.get("text") or data.get("message") or ""

        try:
            result = process_manual_link_request(sender, text)
            status_code = 200 if result.get("ok") else 403
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        except Exception as exc:
            print(f"[MANUAL_LINK_ERROR] {exc}", flush=True)
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
            )

    def log_message(self, format, *args):
        return


def main():
    ensure_storage()

    scheduler_thread = threading.Thread(
        target=auto_30min_worker,
        name="Auto30MinTrendingScheduler",
        daemon=True,
    )
    scheduler_thread.start()

    server = ThreadingHTTPServer((WEBHOOK_HOST, WEBHOOK_PORT), WebhookHandler)
    print(
        f"Bot running | TikTok Trending Auto-Post every {AUTO_POST_INTERVAL_MINUTES}m | "
        f"Manual webhook: http://{WEBHOOK_HOST}:{WEBHOOK_PORT}/webhook/whatsapp",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping bot...", flush=True)
    finally:
        STOP_EVENT.set()
        server.server_close()


if __name__ == "__main__":
    main()
