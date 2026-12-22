import logging
import os
import re
import shutil
import threading
import time
import uuid
from collections import defaultdict, deque
from urllib.parse import quote, urlparse
from xml.sax.saxutils import escape as xml_escape

import yt_dlp
from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
)

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("tiktok-mp3")

app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024  # 64 KB max request body

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOAD_FOLDER = os.environ.get("DOWNLOAD_FOLDER", os.path.join(BASE_DIR, "downloads"))
os.makedirs(DOWNLOAD_FOLDER, exist_ok=True)

ALLOWED_QUALITIES = {"128", "192", "320"}
DEFAULT_QUALITY = "192"
MAX_DURATION_SECONDS = int(os.environ.get("MAX_DURATION_SECONDS", "900"))  # 15 min
MAX_FILE_SIZE_BYTES = int(os.environ.get("MAX_FILE_SIZE_BYTES", str(50 * 1024 * 1024)))
ORPHAN_MAX_AGE_SECONDS = int(os.environ.get("ORPHAN_MAX_AGE_SECONDS", "900"))
SOCKET_TIMEOUT_SECONDS = int(os.environ.get("SOCKET_TIMEOUT_SECONDS", "25"))

INFO_RATE_LIMIT = int(os.environ.get("INFO_RATE_LIMIT", "12"))
CONVERT_RATE_LIMIT = int(os.environ.get("CONVERT_RATE_LIMIT", "6"))
RATE_WINDOW_SECONDS = 60

TIKTOK_URL_EXTRACT_RE = re.compile(
    r"https?://(?:[a-zA-Z0-9-]+\.)*tiktok\.com/[^\s<>\"'\]\)]+",
    re.IGNORECASE,
)

_rate_buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)
_rate_lock = threading.Lock()


def get_client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def is_rate_limited(scope: str, limit: int) -> bool:
    if limit <= 0:
        return False
    now = time.monotonic()
    key = (scope, get_client_ip())
    with _rate_lock:
        bucket = _rate_buckets[key]
        while bucket and now - bucket[0] > RATE_WINDOW_SECONDS:
            bucket.popleft()
        if len(bucket) >= limit:
            return True
        bucket.append(now)
        return False


def cleanup_old_downloads() -> None:
    """Remove any leftover job directories older than ORPHAN_MAX_AGE_SECONDS."""
    now = time.time()
    try:
        for entry in os.scandir(DOWNLOAD_FOLDER):
            try:
                if now - entry.stat().st_mtime > ORPHAN_MAX_AGE_SECONDS:
                    if entry.is_dir(follow_symlinks=False):
                        shutil.rmtree(entry.path, ignore_errors=True)
                    else:
                        os.remove(entry.path)
            except OSError:
                continue
    except OSError:
        logger.warning("Could not scan download folder for cleanup", exc_info=True)


def extract_and_validate_tiktok_url(raw_input: str | None) -> tuple[str | None, str | None]:
    """Extract a TikTok URL from raw text (including share messages) and validate it."""
    if not raw_input or not isinstance(raw_input, str):
        return None, "يرجى إدخال رابط فيديو TikTok."

    text = raw_input.strip()
    if not text:
        return None, "يرجى إدخال رابط فيديو TikTok."

    if len(text) > 2048:
        return None, "الرابط طويل جداً، يرجى التحقق منه."

    candidate = text
    if not re.match(r"^https?://", candidate, re.IGNORECASE):
        match = TIKTOK_URL_EXTRACT_RE.search(text)
        if match:
            candidate = match.group(0)
        elif "tiktok.com" in text.lower():
            candidate = "https://" + text
        else:
            return None, "الرابط المدخل لا يبدو رابط TikTok صحيحاً."
    else:
        match = TIKTOK_URL_EXTRACT_RE.search(text)
        if match:
            candidate = match.group(0)

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ("http", "https"):
        return None, "يُسمح فقط بروابط http أو https."

    if parsed.username or parsed.password:
        return None, "الرابط غير صالح."

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if hostname != "tiktok.com" and not hostname.endswith(".tiktok.com"):
        return None, "هذا الموقع يدعم روابط TikTok فقط: tiktok.com أو vt.tiktok.com أو vm.tiktok.com"

    if not parsed.path or parsed.path == "/":
        return None, "يرجى لصق رابط فيديو محدد وليس الصفحة الرئيسية لـ TikTok."

    return candidate, None


def format_duration(seconds: int | float | None) -> str:
    if not seconds or seconds < 0:
        return "غير محدد"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def sanitize_filename(title: str | None, fallback: str = "tiktok-audio") -> str:
    if not title:
        return f"{fallback}.mp3"
    # Remove path separators, control chars, and characters forbidden on Windows/macOS/Linux
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t\x00-\x1f]+', " ", title)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._")
    if len(cleaned) > 80:
        cleaned = cleaned[:80].rstrip(" ._")
    if not cleaned:
        cleaned = fallback
    return f"{cleaned}.mp3"


def translate_ytdlp_error(err: Exception) -> tuple[str, int]:
    msg = str(err).lower()
    if "private" in msg or "login" in msg or "sign in" in msg:
        return "هذا الفيديو خاص أو يتطلب تسجيل الدخول، لا يمكن تحويله.", 422
    if "not available" in msg or "unavailable" in msg or "removed" in msg or "deleted" in msg:
        return "الفيديو غير متاح أو تم حذفه من TikTok.", 404
    if "geo" in msg or "region" in msg or "country" in msg:
        return "هذا الفيديو غير متاح في منطقة الخادم الحالية.", 422
    if "unsupported url" in msg:
        return "الرابط غير مدعوم، تأكد أنه رابط فيديو عام على TikTok.", 400
    if "ffmpeg" in msg or "ffprobe" in msg:
        return "خدمة معالجة الصوت (FFmpeg) غير متوفرة حالياً على الخادم.", 503
    if "timed out" in msg or "timeout" in msg:
        return "انتهت مهلة الاتصال بـ TikTok، يرجى المحاولة مرة أخرى.", 504
    if "rate" in msg or "429" in msg:
        return "تم تجاوز حد الطلبات لدى TikTok مؤقتاً، حاول بعد قليل.", 429
    if "file is larger" in msg or "filesize" in msg:
        return "حجم المقطع يتجاوز الحد المسموح به للتحميل.", 413
    return "تعذر جلب أو تحويل هذا الفيديو. تأكد من أن الرابط عام وصحيح ثم حاول مجدداً.", 422


def base_ydl_opts() -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": SOCKET_TIMEOUT_SECONDS,
        "retries": 2,
        "extractor_retries": 2,
        "geo_bypass": False,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        },
    }


def read_request_payload() -> dict:
    if request.is_json:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}
    return request.form.to_dict()


def wants_json_response() -> bool:
    if request.is_json:
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


@app.after_request
def add_security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    return response


def get_public_base_url() -> str:
    configured = os.environ.get("SITE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    forwarded_proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
    scheme = forwarded_proto if forwarded_proto in ("http", "https") else request.scheme
    host = request.host.strip()
    return f"{scheme}://{host}"


DEFAULT_GOOGLE_SITE_VERIFICATION = "Lvx7pjtlQaj4MtN--p95rPISRb3qsUdk5c11HaMfVE8"


@app.context_processor
def inject_seo_context() -> dict:
    base_url = get_public_base_url()
    verification = (
        os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip()
        or DEFAULT_GOOGLE_SITE_VERIFICATION
    )
    return {
        "canonical_url": f"{base_url}/",
        "og_image_url": f"{base_url}/static/og-image.jpg",
        "google_site_verification": verification,
    }


@app.route("/")
def home():
    return render_template(
        "index.html",
        ffmpeg_ready=bool(shutil.which("ffmpeg")),
    )


@app.route("/health")
def health():
    return jsonify(
        {
            "status": "ok",
            "ffmpeg": bool(shutil.which("ffmpeg")),
        }
    )


@app.route("/robots.txt")
def robots():
    sitemap_url = f"{get_public_base_url()}/sitemap.xml"
    body = f"User-agent: *\nAllow: /\nSitemap: {sitemap_url}\n"
    return Response(body, mimetype="text/plain")


@app.route("/sitemap.xml")
def sitemap():
    loc = xml_escape(f"{get_public_base_url()}/")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        f"    <loc>{loc}</loc>\n"
        "    <changefreq>weekly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>\n"
        "</urlset>\n"
    )
    return Response(xml, mimetype="application/xml")


@app.route("/favicon.ico")
def favicon():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="8" fill="#D42A4A"/>'
        '<path d="M11 19v-6m5 10V9m5 12v-8" stroke="#fff" stroke-width="2.6" stroke-linecap="round"/>'
        "</svg>"
    )
    return Response(svg, mimetype="image/svg+xml")


@app.route("/api/info", methods=["POST"])
def video_info():
    if is_rate_limited("info", INFO_RATE_LIMIT):
        return jsonify({"error": "عدد الطلبات كبير جداً، يرجى الانتظار دقيقة ثم المحاولة."}), 429

    payload = read_request_payload()
    url, error = extract_and_validate_tiktok_url(payload.get("url"))
    if error:
        return jsonify({"error": error}), 400

    opts = base_ydl_opts()
    opts["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as exc:
        logger.warning("Info fetch failed for url=%s: %s", url, exc)
        message, status = translate_ytdlp_error(exc)
        return jsonify({"error": message}), status
    except Exception:
        logger.exception("Unexpected error fetching info for url=%s", url)
        return jsonify({"error": "حدث خطأ غير متوقع أثناء قراءة بيانات الفيديو."}), 500

    if not info:
        return jsonify({"error": "لم يتم العثور على بيانات لهذا الرابط."}), 404

    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            return jsonify({"error": "لم يتم العثور على فيديو داخل هذا الرابط."}), 404
        info = entries[0]

    duration = info.get("duration")
    if duration and duration > MAX_DURATION_SECONDS:
        max_mins = MAX_DURATION_SECONDS // 60
        return (
            jsonify(
                {
                    "error": f"مدة الفيديو تتجاوز الحد المسموح به ({max_mins} دقيقة)."
                }
            ),
            422,
        )

    thumbnail = info.get("thumbnail") or ""
    if not thumbnail.startswith(("https://", "http://")):
        thumbnail = ""

    return jsonify(
        {
            "id": str(info.get("id") or ""),
            "title": (info.get("title") or "مقطع صوتي من TikTok").strip()[:160],
            "uploader": (info.get("uploader") or info.get("creator") or "مستخدم TikTok").strip(),
            "duration": duration or 0,
            "duration_formatted": format_duration(duration),
            "thumbnail": thumbnail,
            "webpage_url": url,
        }
    )


@app.route("/convert", methods=["POST"])
def convert():
    if is_rate_limited("convert", CONVERT_RATE_LIMIT):
        msg = "تم تجاوز حد التحويل مؤقتاً، يرجى الانتظار دقيقة ثم المحاولة."
        return (jsonify({"error": msg}), 429) if wants_json_response() else (
            render_template("index.html", error=msg, ffmpeg_ready=bool(shutil.which("ffmpeg"))),
            429,
        )

    payload = read_request_payload()
    url, error = extract_and_validate_tiktok_url(payload.get("url"))
    if error:
        return (jsonify({"error": error}), 400) if wants_json_response() else (
            render_template("index.html", error=error, ffmpeg_ready=bool(shutil.which("ffmpeg"))),
            400,
        )

    quality = str(payload.get("quality", DEFAULT_QUALITY)).strip()
    if quality not in ALLOWED_QUALITIES:
        quality = DEFAULT_QUALITY

    if not shutil.which("ffmpeg"):
        msg = "أداة FFmpeg غير مثبتة على الخادم حالياً. يرجى نشر المشروع باستخدام Dockerfile."
        return (jsonify({"error": msg}), 503) if wants_json_response() else (
            render_template("index.html", error=msg, ffmpeg_ready=False),
            503,
        )

    cleanup_old_downloads()

    job_id = str(uuid.uuid4())
    job_dir = os.path.join(DOWNLOAD_FOLDER, job_id)
    os.makedirs(job_dir, exist_ok=True)
    output_template = os.path.join(job_dir, "audio.%(ext)s")

    duration_rejected = False

    def duration_filter(info, *, incomplete):
        nonlocal duration_rejected
        duration = info.get("duration")
        if duration and duration > MAX_DURATION_SECONDS:
            duration_rejected = True
            return f"Video exceeds maximum allowed duration of {MAX_DURATION_SECONDS} seconds."
        return None

    ydl_opts = base_ydl_opts()
    ydl_opts.update(
        {
            "format": "bestaudio/best",
            "outtmpl": output_template,
            "max_filesize": MAX_FILE_SIZE_BYTES,
            "match_filter": duration_filter,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": quality,
                }
            ],
        }
    )

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        logger.warning("Conversion failed for url=%s: %s", url, exc)
        if duration_rejected or "exceeds maximum allowed duration" in str(exc).lower():
            max_mins = MAX_DURATION_SECONDS // 60
            message, status = f"مدة الفيديو تتجاوز الحد المسموح به ({max_mins} دقيقة).", 422
        else:
            message, status = translate_ytdlp_error(exc)
        return (jsonify({"error": message}), status) if wants_json_response() else (
            render_template("index.html", error=message, ffmpeg_ready=True),
            status,
        )
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)
        logger.exception("Unexpected error converting url=%s", url)
        message = "حدث خطأ أثناء تحويل الفيديو إلى MP3. يرجى المحاولة مجدداً."
        return (jsonify({"error": message}), 500) if wants_json_response() else (
            render_template("index.html", error=message, ffmpeg_ready=True),
            500,
        )

    mp3_path = os.path.join(job_dir, "audio.mp3")
    if not os.path.isfile(mp3_path):
        # Fallback: locate any .mp3 generated inside job_dir
        candidates = [
            os.path.join(job_dir, name)
            for name in os.listdir(job_dir)
            if name.lower().endswith(".mp3")
        ]
        if not candidates:
            shutil.rmtree(job_dir, ignore_errors=True)
            duration = (info or {}).get("duration") if isinstance(info, dict) else None
            if duration_rejected or (duration and duration > MAX_DURATION_SECONDS):
                max_mins = MAX_DURATION_SECONDS // 60
                message = f"مدة الفيديو تتجاوز الحد المسموح به ({max_mins} دقيقة)."
            else:
                message = "تعذر استخراج ملف MP3 من هذا الرابط. تأكد من أنه يحتوي على صوت."
            return (jsonify({"error": message}), 422) if wants_json_response() else (
                render_template("index.html", error=message, ffmpeg_ready=True),
                422,
            )
        mp3_path = candidates[0]

    title = None
    if isinstance(info, dict):
        if info.get("_type") == "playlist" and info.get("entries"):
            first = next((e for e in info["entries"] if e), None)
            title = (first or {}).get("title")
        else:
            title = info.get("title")

    download_name = sanitize_filename(title, fallback=f"tiktok-{job_id[:8]}")
    ascii_fallback = re.sub(r"[^\x20-\x7E]+", "", download_name).strip(" ._")
    if not ascii_fallback.lower().endswith(".mp3") or len(ascii_fallback) <= 4:
        ascii_fallback = f"tiktok-{job_id[:8]}.mp3"
    file_size = os.path.getsize(mp3_path)

    def stream_and_cleanup():
        try:
            with open(mp3_path, "rb") as audio_file:
                while True:
                    chunk = audio_file.read(64 * 1024)
                    if not chunk:
                        break
                    yield chunk
        finally:
            shutil.rmtree(job_dir, ignore_errors=True)

    response = Response(stream_and_cleanup(), mimetype="audio/mpeg")
    response.headers["Content-Disposition"] = (
        f'attachment; filename="{ascii_fallback}"; '
        f"filename*=UTF-8''{quote(download_name)}"
    )
    response.headers["Content-Length"] = str(file_size)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(404)
def not_found(_err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "المسار غير موجود."}), 404
    return render_template("index.html", error="الصفحة غير موجودة.", ffmpeg_ready=bool(shutil.which("ffmpeg"))), 404


@app.errorhandler(405)
def method_not_allowed(_err):
    return jsonify({"error": "طريقة الطلب غير مدعومة."}), 405


@app.errorhandler(413)
def payload_too_large(_err):
    return jsonify({"error": "حجم الطلب أكبر من المسموح به."}), 413


@app.errorhandler(500)
def server_error(_err):
    if wants_json_response() or request.path.startswith("/api/"):
        return jsonify({"error": "حدث خطأ داخلي في الخادم."}), 500
    return render_template("index.html", error="حدث خطأ داخلي في الخادم.", ffmpeg_ready=bool(shutil.which("ffmpeg"))), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
