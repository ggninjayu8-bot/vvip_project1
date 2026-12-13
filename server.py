import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from flask import Flask, request, jsonify, send_from_directory
import yt_dlp

app = Flask(__name__, static_folder=".", static_url_path="")
BASE_DIR = os.path.abspath(".")
DOWNLOAD_FOLDER = os.path.join(BASE_DIR, "downloads")
OUTPUT_FOLDER = os.path.join(BASE_DIR, "tools_output")
os.makedirs(DOWNLOAD_FOLDER, exist_ok=True)
os.makedirs(OUTPUT_FOLDER, exist_ok=True)

START_TIME = time.time()
state_lock = threading.Lock()
download_state = {
    "status": "idle",
    "progress": 0.0,
    "speed": "-",
    "eta": "-",
    "message": "Siap mengunduh.",
    "last_file": "",
    "history": []
}

def clean_ansi(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", str(text or "")).strip()

def format_duration(sec):
    if not sec and sec != 0:
        return "-"
    try:
        sec = int(sec)
        h = sec // 3600
        m = (sec % 3600) // 60
        s = sec % 60
        return f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"
    except Exception:
        return "-"

def format_uptime(seconds):
    sec = max(0, int(seconds))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h:02d}j {m:02d}m {s:02d}d"

def folder_summary(folder):
    files = [f for f in os.listdir(folder) if os.path.isfile(os.path.join(folder, f))]
    total_bytes = sum(os.path.getsize(os.path.join(folder, f)) for f in files)
    return len(files), round(total_bytes / (1024 * 1024), 2)

def build_format_selector(quality, fmt):
    if fmt == "mp3":
        return "bestaudio/best"
    q = (quality or "best").lower()
    if q == "1080":
        return "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]/best"
    if q == "720":
        return "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best"
    if q == "480":
        return "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/best[height<=480][ext=mp4]/best[height<=480]/best"
    return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"

def run_download_job(url, fmt, quality):
    global download_state
    with state_lock:
        download_state["status"] = "downloading"
        download_state["progress"] = 0.0
        download_state["speed"] = "-"
        download_state["eta"] = "-"
        download_state["message"] = f"Menyiapkan unduhan: {url}"
        download_state["last_file"] = ""

    def progress_hook(d):
        st = d.get("status")
        if st == "downloading":
            raw_pct = clean_ansi(d.get("_percent_str", "0%")).replace("%", "")
            try:
                pct = max(0.0, min(100.0, float(raw_pct)))
            except Exception:
                pct = 0.0
            spd = clean_ansi(d.get("_speed_str", "-")) or "-"
            eta = clean_ansi(d.get("_eta_str", "-")) or "-"
            with state_lock:
                download_state["progress"] = pct
                download_state["speed"] = spd
                download_state["eta"] = eta
                download_state["message"] = f"Mengunduh... {pct:.1f}% • Kecepatan {spd} • Sisa {eta}"
        elif st == "finished":
            fname = os.path.basename(d.get("filename", ""))
            with state_lock:
                download_state["progress"] = 98.0
                download_state["last_file"] = fname
                download_state["message"] = f"Memproses file akhir: {fname}"

    ydl_opts = {
        "outtmpl": os.path.join(DOWNLOAD_FOLDER, "%(title)s [%(id)s].%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [progress_hook],
        "format": build_format_selector(quality, fmt),
    }

    if fmt == "mp3":
        ydl_opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": quality if quality in ("128", "192", "320") else "192",
        }]

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or "Media"
        with state_lock:
            download_state["status"] = "done"
            download_state["progress"] = 100.0
            download_state["speed"] = "-"
            download_state["eta"] = "00:00"
            download_state["message"] = f"Selesai! '{title}' tersimpan di folder downloads/."
            download_state["history"].insert(0, {
                "title": title,
                "url": url,
                "format": fmt.upper(),
                "quality": quality.upper(),
                "time": time.strftime("%H:%M:%S")
            })
            download_state["history"] = download_state["history"][:15]
    except Exception as e:
        with state_lock:
            download_state["status"] = "error"
            download_state["message"] = f"Gagal mengunduh: {e}"

def resolve_media_path(filename):
    safe = os.path.basename(filename or "")
    for folder in (DOWNLOAD_FOLDER, OUTPUT_FOLDER):
        p = os.path.join(folder, safe)
        if os.path.isfile(p):
            return p
    return None

@app.route("/")
def serve_index():
    return send_from_directory(".", "index.html")

@app.route("/api/admin/stats")
def api_admin_stats():
    dl_count, dl_mb = folder_summary(DOWNLOAD_FOLDER)
    op_count, op_mb = folder_summary(OUTPUT_FOLDER)
    with state_lock:
        hist = list(download_state.get("history", []))
        last_status = download_state.get("status", "idle")
    return jsonify({
        "ok": True,
        "role": "admin",
        "uptime": format_uptime(time.time() - START_TIME),
        "downloads_count": dl_count,
        "downloads_mb": dl_mb,
        "outputs_count": op_count,
        "outputs_mb": op_mb,
        "history_count": len(hist),
        "history": hist[:8],
        "last_status": last_status,
        "ffmpeg_installed": shutil.which("ffmpeg") is not None
    })

@app.route("/api/admin/clear", methods=["POST"])
def api_admin_clear():
    data = request.get_json(silent=True) or {}
    target = (data.get("target") or "").strip().lower()
    if target == "downloads":
        folder = DOWNLOAD_FOLDER
    elif target == "outputs":
        folder = OUTPUT_FOLDER
    else:
        return jsonify({"ok": False, "message": "Target folder tidak valid."}), 400
    removed = 0
    for name in os.listdir(folder):
        p = os.path.join(folder, name)
        if os.path.isfile(p):
            os.remove(p)
            removed += 1
    return jsonify({"ok": True, "message": f"Berhasil menghapus {removed} file di {target}/."})

@app.route("/api/info", methods=["POST"])
def api_info():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "message": "Masukkan URL media terlebih dahulu."}), 400
    try:
        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        return jsonify({
            "ok": True,
            "info": {
                "title": info.get("title") or "Tanpa Judul",
                "uploader": info.get("uploader") or info.get("channel") or "-",
                "duration": format_duration(info.get("duration")),
                "thumbnail": info.get("thumbnail") or "",
                "extractor": info.get("extractor_key") or "Media"
            }
        })
    except Exception as e:
        return jsonify({"ok": False, "message": f"Gagal mengambil info media: {e}"}), 400

@app.route("/api/download", methods=["POST"])
def api_download():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    fmt = (data.get("format") or "mp4").strip().lower()
    quality = (data.get("quality") or "best").strip().lower()

    if not url:
        return jsonify({"ok": False, "message": "URL tidak boleh kosong."}), 400
    if fmt not in ("mp4", "mp3"):
        fmt = "mp4"

    with state_lock:
        if download_state["status"] == "downloading":
            return jsonify({"ok": False, "message": "Masih ada proses download yang berjalan."}), 409

    t = threading.Thread(target=run_download_job, args=(url, fmt, quality), daemon=True)
    t.start()
    return jsonify({"ok": True, "message": "Proses download dimulai."})

@app.route("/api/status")
def api_status():
    with state_lock:
        return jsonify(dict(download_state))

@app.route("/api/files")
def api_files():
    files = []
    for name in sorted(os.listdir(DOWNLOAD_FOLDER)):
        p = os.path.join(DOWNLOAD_FOLDER, name)
        if os.path.isfile(p):
            files.append({
                "name": name,
                "size_mb": round(os.path.getsize(p) / (1024 * 1024), 2)
            })
    outputs = []
    for name in sorted(os.listdir(OUTPUT_FOLDER)):
        p = os.path.join(OUTPUT_FOLDER, name)
        if os.path.isfile(p):
            outputs.append({
                "name": name,
                "size_mb": round(os.path.getsize(p) / (1024 * 1024), 2)
            })
    return jsonify({"files": files, "outputs": outputs})

@app.route("/api/files/<path:filename>", methods=["DELETE"])
def delete_file(filename):
    safe_name = os.path.basename(filename)
    for folder in (DOWNLOAD_FOLDER, OUTPUT_FOLDER):
        target = os.path.join(folder, safe_name)
        if os.path.isfile(target):
            os.remove(target)
            return jsonify({"ok": True})
    return jsonify({"ok": False, "message": "File tidak ditemukan."}), 404

@app.route("/api/tools/extract-audio", methods=["POST"])
def tool_extract_audio():
    if not shutil.which("ffmpeg"):
        return jsonify({"ok": False, "message": "FFmpeg belum terinstal (jalankan: pkg install ffmpeg)."}), 400
    data = request.get_json(silent=True) or {}
    src_path = resolve_media_path(data.get("filename"))
    if not src_path:
        return jsonify({"ok": False, "message": "File sumber tidak ditemukan."}), 404
    bitrate = str(data.get("bitrate") or "192")
    if bitrate not in ("128", "192", "320"):
        bitrate = "192"
    stem = os.path.splitext(os.path.basename(src_path))[0]
    out_name = f"{stem}_{bitrate}kbps.mp3"
    out_path = os.path.join(OUTPUT_FOLDER, out_name)
    cmd = ["ffmpeg", "-y", "-i", src_path, "-vn", "-b:a", f"{bitrate}k", out_path]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.isfile(out_path):
        return jsonify({"ok": False, "message": f"Gagal ekstrak audio: {proc.stderr[-300:]}"}), 500
    return jsonify({"ok": True, "message": f"Audio berhasil dibuat: {out_name}", "output": out_name})

@app.route("/api/tools/trim", methods=["POST"])
def tool_trim():
    if not shutil.which("ffmpeg"):
        return jsonify({"ok": False, "message": "FFmpeg belum terinstal (jalankan: pkg install ffmpeg)."}), 400
    data = request.get_json(silent=True) or {}
    src_path = resolve_media_path(data.get("filename"))
    if not src_path:
        return jsonify({"ok": False, "message": "File sumber tidak ditemukan."}), 404
    start_sec = max(0.0, float(data.get("start") or 0))
    duration_sec = max(1.0, float(data.get("duration") or 15))
    stem, ext = os.path.splitext(os.path.basename(src_path))
    out_name = f"{stem}_trim_{int(start_sec)}s_{int(duration_sec)}s{ext or '.mp4'}"
    out_path = os.path.join(OUTPUT_FOLDER, out_name)
    cmd = [
        "ffmpeg", "-y", "-ss", str(start_sec), "-i", src_path,
        "-t", str(duration_sec), "-c", "copy", out_path
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.isfile(out_path):
        cmd_re = [
            "ffmpeg", "-y", "-ss", str(start_sec), "-i", src_path,
            "-t", str(duration_sec), out_path
        ]
        proc = subprocess.run(cmd_re, capture_output=True, text=True)
    if proc.returncode != 0 or not os.path.isfile(out_path):
        return jsonify({"ok": False, "message": f"Gagal memotong media: {proc.stderr[-300:]}"}), 500
    return jsonify({"ok": True, "message": f"Potongan tersimpan: {out_name}", "output": out_name})

@app.route("/api/tools/zip-all", methods=["POST"])
def tool_zip_all():
    all_files = []
    for folder in (DOWNLOAD_FOLDER, OUTPUT_FOLDER):
        for name in os.listdir(folder):
            p = os.path.join(folder, name)
            if os.path.isfile(p) and not name.endswith(".zip"):
                all_files.append((p, name))
    if not all_files:
        return jsonify({"ok": False, "message": "Belum ada file media untuk di-ZIP."}), 400
    zip_name = f"VVIP_Media_Bundle_{time.strftime('%Y%m%d_%H%M%S')}.zip"
    zip_path = os.path.join(OUTPUT_FOLDER, zip_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p, name in all_files:
            zf.write(p, name)
    return jsonify({"ok": True, "message": f"Bundle ZIP dibuat ({len(all_files)} file): {zip_name}", "output": zip_name})

@app.route("/downloads/<path:filename>")
def get_downloaded_file(filename):
    return send_from_directory(DOWNLOAD_FOLDER, filename, as_attachment=True)

@app.route("/outputs/<path:filename>")
def get_output_file(filename):
    return send_from_directory(OUTPUT_FOLDER, filename, as_attachment=True)

if __name__ == "__main__":
    print("=" * 48)
    print("  VVIP PROJECT berjalan di:")
    print("  http://127.0.0.1:5000")
    print("  Tekan CTRL+C untuk menghentikan server.")
    print("=" * 48)
    app.run(host="127.0.0.1", port=5000, debug=False)
