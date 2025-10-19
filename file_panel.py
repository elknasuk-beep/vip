# file_panel.py - VIP Panel + Video Downloader (Complete Edition)
import os, re, time, json, threading, requests, zipfile, subprocess, base64, shutil, random
from typing import List, Tuple
from urllib.parse import urlparse, parse_qs
from fastapi import FastAPI, File, UploadFile, Form, Cookie
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

try:
    import psutil
except Exception:
    psutil = None

import yt_dlp

# ===== Configuration =====
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
NOTES_FILE = os.path.join(UPLOAD_DIR, "notes.txt")

TELEGRAM_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TG_CHAT_ID", "")
ADMIN_USER = "محمد"

# aria2 (optional)
ARIA2_PATH = r"C:\aria2\aria2c.exe"
ARIA2_RPC_PORT = 6800
ARIA2_SECRET = "gold123"
TORRENT_GIDS = os.path.join(UPLOAD_DIR, "torrent_gids.txt")

# Invidious instances for fallback
INVIDIOUS = [
    "https://yewtu.be",
    "https://vid.puffyan.us",
    "https://invidious.flokinet.to",
    "https://inv.nadeko.net",
    "https://invidious.privacyredirect.com"
]

app = FastAPI()

# ===== Helper Functions =====
def tg_enabled() -> bool:
    return bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)

def send_file_to_telegram(path: str):
    if not tg_enabled():
        return
    try:
        with open(path, "rb") as f:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendDocument",
                data={"chat_id": TELEGRAM_CHAT_ID},
                files={"document": (os.path.basename(path), f)},
                timeout=60
            )
    except Exception as e:
        print(f"Telegram send error: {e}")

def get_saved_notes(max_age_secs=3600) -> List[str]:
    if not os.path.isfile(NOTES_FILE):
        return []
    now = time.time()
    out = []
    try:
        with open(NOTES_FILE, "r", encoding="utf-8") as f:
            for line in f:
                if "|:|" in line:
                    t, m = line.split("|:|", 1)
                    try:
                        if now - float(t) <= max_age_secs:
                            out.append(m.strip())
                    except ValueError:
                        continue
    except Exception:
        pass
    return out

def save_note(msg: str):
    with open(NOTES_FILE, "a", encoding="utf-8") as f:
        f.write(f"{time.time()}|:|{msg.strip()}\n")

def get_system_stats():
    used_pct, free_gb = 0.0, 0.0
    try:
        d = shutil.disk_usage(BASE_DIR)
        used_pct = round(((d.total - d.free) / d.total) * 100, 1)
        free_gb = round(d.free / (1024 ** 3), 2)
    except Exception:
        pass
    cpu = psutil.cpu_percent() if psutil else 0.0
    mem = psutil.virtual_memory().percent if psutil else 0.0
    return {"cpu": cpu, "memory": mem, "disk_used": used_pct, "disk_free": free_gb}

def backup_worker():
    if not tg_enabled():
        return
    while True:
        try:
            stamp = time.strftime("%Y%m%d__%H%M")
            zname = f"backup_{stamp}.zip"
            zpath = os.path.join(BASE_DIR, zname)
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
                for root, _, files in os.walk(UPLOAD_DIR):
                    for file in files:
                        fp = os.path.join(root, file)
                        arc = os.path.relpath(fp, UPLOAD_DIR)
                        z.write(fp, arc)
            send_file_to_telegram(zpath)
            if os.path.isfile(zpath):
                os.remove(zpath)
        except Exception as e:
            print(f"Backup error: {e}")
        time.sleep(3600)

threading.Thread(target=backup_worker, daemon=True).start()

# ===== aria2 helpers =====
def ensure_aria2_rpc():
    try:
        requests.post(
            f"http://127.0.0.1:{ARIA2_RPC_PORT}/jsonrpc",
            json={"jsonrpc": "2.0", "id": "q", "method": "aria2.getVersion", "params": [f"token:{ARIA2_SECRET}"]},
            timeout=1
        )
    except Exception:
        try:
            if os.path.isfile(ARIA2_PATH):
                subprocess.Popen([
                    ARIA2_PATH, "--enable-rpc=true",
                    f"--rpc-listen-port={ARIA2_RPC_PORT}",
                    f"--rpc-secret={ARIA2_SECRET}",
                    "--dir", UPLOAD_DIR
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(1)
        except Exception as e:
            print(f"aria2 start error: {e}")

def aria2_call(method, params=None):
    if params is None:
        params = []
    url = f"http://127.0.0.1:{ARIA2_RPC_PORT}/jsonrpc"
    data = {"jsonrpc": "2.0", "id": "x", "method": method, "params": [f"token:{ARIA2_SECRET}", *params]}
    r = requests.post(url, json=data, timeout=10)
    r.raise_for_status()
    return r.json().get("result")

def save_gid(name, gid):
    with open(TORRENT_GIDS, "a", encoding="utf-8") as f:
        f.write(f"{gid}|:|{name}\n")

def load_gids() -> List[Tuple[str, str]]:
    out = []
    if os.path.isfile(TORRENT_GIDS):
        with open(TORRENT_GIDS, "r", encoding="utf-8") as f:
            for line in f:
                if "|:|" in line:
                    gid, name = line.strip().split("|:|", 1)
                    out.append((gid, name))
    return out

# ===== Video Download Helpers =====
def extract_yt_id(url: str) -> str:
    try:
        u = urlparse(url)
        if u.netloc in ("youtu.be", "www.youtu.be"):
            return u.path.lstrip("/").split("?")[0]
        if "youtube" in u.netloc:
            q = parse_qs(u.query)
            if "v" in q:
                return q["v"][0]
            m = re.search(r"/shorts/([A-Za-z0-9_-]{6,})", u.path)
            if m:
                return m.group(1)
        m = re.search(r"([A-Za-z0-9_-]{11})", url)
        return m.group(1) if m else ""
    except Exception:
        return ""

def _format_label(f):
    fid = f.get("format_id", "")
    res = f.get("resolution") or (f"{f.get('height', '')}p" if f.get("height") else "")
    ext = f.get("ext", "")
    br = f.get("tbr") or f.get("abr") or f.get("vbr")
    br_str = f" {int(br)}kbps" if br else ""
    has_audio = f.get("acodec") not in (None, "none")
    has_video = f.get("vcodec") not in (None, "none")
    media = ""
    if has_video and has_audio:
        media = " [video+audio]"
    elif has_video:
        media = " [video only]"
    elif has_audio:
        media = " [audio only]"
    size = f.get("filesize") or f.get("filesize_approx")
    size_str = f" ~{round(size / 1024 / 1024, 1)}MB" if size else ""
    return f"[{fid}] {res} {ext}{br_str}{media}{size_str}".strip()

def get_ytdlp_opts(skip_download=False, outtmpl=None, fmt=None, use_browser_cookies=False):
    """
    Enhanced yt-dlp options based on official documentation.
    Uses cookies-from-browser when available for best compatibility.
    """
    base = {
        "quiet": True,
        "no_warnings": False,
        "geo_bypass": True,
        "nocheckcertificate": True,
        # Enhanced extractor args for YouTube as per official docs
        "extractor_args": {
            "youtube": {
                "player_client": ["android", "web", "tv", "ios"],
                "skip": ["hls", "dash"]  # Focus on progressive/direct streams
            }
        },
        "http_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-us,en;q=0.5",
            "Sec-Fetch-Mode": "navigate"
        }
    }
    
    if skip_download:
        base["skip_download"] = True
    if outtmpl:
        base["outtmpl"] = outtmpl
    if fmt:
        base["format"] = fmt
    
    # Try multiple authentication strategies
    opts_list = []
    
    # Strategy 1: Browser cookies (most reliable per docs)
    if use_browser_cookies:
        for browser in ["chrome", "firefox", "edge", "brave"]:
            try:
                opts_list.append({**base, "cookiesfrombrowser": (browser, None, None, None)})
            except Exception:
                pass
    
    # Strategy 2: Cookies file if exists
    cookies_txt = os.path.join(BASE_DIR, "cookies.txt")
    if os.path.isfile(cookies_txt):
        opts_list.append({**base, "cookiefile": cookies_txt})
    
    # Strategy 3: No cookies (may work for public videos)
    opts_list.append(base)
    
    return opts_list

def _probe_video_info(url):
    """Try to extract video info with multiple fallback strategies"""
    last_err = None
    
    # Try with browser cookies first
    for opts in get_ytdlp_opts(skip_download=True, use_browser_cookies=True):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=False)
        except Exception as e:
            last_err = e
            continue
    
    # If all fail, raise last error
    if last_err:
        raise last_err
    raise RuntimeError("Failed to extract video information")

def _download_video_direct(url, fmt, outtmpl):
    """Download video with multiple fallback strategies"""
    last_err = None
    
    for opts in get_ytdlp_opts(skip_download=False, outtmpl=outtmpl, fmt=fmt, use_browser_cookies=True):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
                return True
        except Exception as e:
            last_err = e
            continue
    
    if last_err:
        raise last_err
    raise RuntimeError("Failed to download video")

# ===== Invidious Fallback =====
def test_invidious_instance(base_url: str) -> bool:
    """Test if an Invidious instance is working"""
    try:
        r = requests.get(f"{base_url}/api/v1/stats", timeout=5)
        if r.status_code != 200:
            return False
        data = r.json()
        # Check if instance is healthy
        pb = data.get("playback", {})
        return bool(pb.get("successfulRequests", 1) >= 1 or pb.get("ratio", 0.1) > 0)
    except Exception:
        return False

def get_working_invidious():
    """Get a working Invidious instance"""
    instances = INVIDIOUS[:]
    random.shuffle(instances)
    for inst in instances:
        if test_invidious_instance(inst):
            return inst
    return INVIDIOUS[0]  # Fallback to first

def inv_list_streams(video_id: str):
    """Get stream list from Invidious API"""
    instance = get_working_invidious()
    try:
        url = f"{instance}/api/v1/videos/{video_id}?fields=title,formatStreams"
        r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        
        data = r.json()
        title = data.get("title", f"video_{video_id}")
        streams = data.get("formatStreams", [])
        
        results = []
        for i, stream in enumerate(streams):
            dl_url = stream.get("url")
            if not dl_url:
                continue
            
            quality = stream.get("qualityLabel") or stream.get("quality", "")
            container = stream.get("type", "")
            
            fid = f"inv:{instance}:{i}:{video_id}"
            label = f"[Invidious-{i}] {quality} {container}"
            
            results.append({
                "fid": fid,
                "label": label,
                "url": dl_url,
                "title": title
            })
        
        return results
    except Exception as e:
        print(f"Invidious error for {instance}: {e}")
        return []

def inv_download_stream(fid: str, dest_dir: str):
    """Download stream from Invidious"""
    try:
        parts = fid.split(":", 3)
        instance = parts[1]
        idx = int(parts[2])
        video_id = parts[3]
    except Exception:
        raise RuntimeError("Invalid Invidious format ID")
    
    url = f"{instance}/api/v1/videos/{video_id}?fields=title,formatStreams"
    r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    
    data = r.json()
    title = data.get("title", f"video_{video_id}")
    streams = data.get("formatStreams", [])
    
    if not streams or idx >= len(streams):
        raise RuntimeError("Stream not found")
    
    stream = streams[idx]
    dl_url = stream.get("url")
    
    if not dl_url:
        raise RuntimeError("No download URL available")
    
    # Create safe filename
    safe_title = "".join(c for c in title if c not in r'\/:*?"<>|')
    filename = f"{safe_title}_{int(time.time())}.mp4"
    filepath = os.path.join(dest_dir, filename)
    
    # Download file
    with requests.get(dl_url, stream=True, timeout=60, headers={"User-Agent": "Mozilla/5.0"}) as rr:
        rr.raise_for_status()
        with open(filepath, "wb") as f:
            for chunk in rr.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
    
    return filepath

# ===== FastAPI Routes =====
@app.get("/", response_class=HTMLResponse)
def home():
    files = [f for f in os.listdir(UPLOAD_DIR) if not f.startswith(".")]
    files.sort(key=lambda x: os.path.getmtime(os.path.join(UPLOAD_DIR, x)), reverse=True)
    file_items = "".join([
        f"<li>{f} - <a href='/download/{f}'>Download</a> - <a href='/delete/{f}'>Delete</a> - <a href='/send_to_tg/{f}'>Send TG</a></li>"
        for f in files
    ]) or "<li class='muted'>لا توجد ملفات حالياً.</li>"
    
    gids = load_gids()
    torrent_items = "".join([
        f"<li>{name} <a href='/torrent_pause/{gid}'>⏸</a> - <a href='/torrent_resume/{gid}'>▶️</a> - <a href='/torrent_remove/{gid}'>⏹</a></li>"
        for gid, name in gids
    ]) or "<li class='muted'>لا توجد مهام تورنت.</li>"

    html = f"""
<!DOCTYPE html><html lang="ar"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>VIP Panel - VIP Panel Edition</title>
<style>
:root{{--gold:#9b7dfc;--ink:#3a2c66;--bg:#ede9f3;--card:#fff;--muted:#b7a8de;--kash:#b76e79;--kash-dark:#9a5963;--kash-lite:#f6e9eb}}
body{{background:var(--bg);font-family:'Cairo',Arial,sans-serif;margin:0;color:var(--ink)}}
.wrap{{max-width:1040px;margin:auto;padding:14px;display:grid;gap:14px}}
.grid{{display:grid;grid-template-columns:1fr;gap:14px}}
@media(min-width:1000px){{.grid{{grid-template-columns:1fr 380px}}}}
.card{{background:var(--card);border-radius:22px;box-shadow:0 2px 16px #c6bbf7;padding:18px 16px}}
h2{{color:#6546d1;margin:6px 0 14px;text-align:center}}
input[type=text],input[type=file],select,.btn{{width:100%;padding:10px 12px;margin:7px 0 12px;border-radius:9px;border:1px solid var(--muted)}}
.btn{{background:var(--gold);color:#fff;border:none;cursor:pointer;font-weight:700}}
.files li{{margin:6px 0;direction:ltr}}
a{{color:#6546d1}}
.muted{{color:#6b5da9;font-size:.95rem}}
.progress-bg{{background:#eadfff;height:26px;border-radius:10px;overflow:hidden}}
.progress-fg{{background:#7a5df7;height:100%;width:0%;color:#fff;text-align:center;font-weight:800;transition:.2s}}
.note-msg{{background:#f5f2ff;border-right:4px solid #7a5df7;padding:8px 10px;border-radius:10px;margin-bottom:6px}}
.kash-card{{background:var(--kash-lite);border:2px solid var(--kash)}}
.kash-title{{color:#fff;background:var(--kash);padding:10px 12px;border-radius:12px;text-align:center;font-weight:800}}
.kash-btn{{background:var(--kash);color:#fff;border:none;padding:10px 12px;border-radius:10px;cursor:pointer;font-weight:800;width:100%;margin:5px 0}}
.kash-btn:hover{{background:var(--kash-dark)}}
.row{{display:grid;grid-template-columns:1fr;gap:10px}}
@media(min-width:640px){{.row{{grid-template-columns:2fr 1fr}}}}
.info-box{{background:#e8f4f8;border-left:4px solid #0288d1;padding:10px;margin:10px 0;border-radius:8px;font-size:0.9em}}
</style>
<script>
async function uploadWithProgress(ev){{
  ev.preventDefault();
  const f=document.getElementById('fileInput').files[0]; if(!f) return;
  const data=new FormData(); data.append('file',f);
  const xhr=new XMLHttpRequest(), bar=document.getElementById('bar');
  xhr.upload.onprogress=(e)=>{{ if(e.lengthComputable){{ const p=Math.round(e.loaded*100/e.total); bar.style.width=p+'%'; bar.innerText=p+'%'; }} }};
  xhr.open('POST','/upload'); xhr.onload=()=>{{bar.style.width='100%';bar.innerText='100%';setTimeout(()=>{{location.reload()}},600)}}; xhr.onerror=()=>{{alert('فشل الرفع')}}; xhr.send(data);
}}
async function sendNote(ev){{
  ev.preventDefault();
  const box=document.getElementById('msgbox'); const v=box.value.trim(); if(!v) return;
  await fetch('/note',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:'msg='+encodeURIComponent(v)}}); box.value=''; refreshNotes();
}}
async function refreshNotes(){{
  try{{const r=await fetch('/notes_json');const d=await r.json();let h="";for(let m of d.notes)h+='<div class="note-msg">'+m+"</div>";document.getElementById('messages').innerHTML=h||"<div class='muted'>لا توجد رسائل حديثة.</div>";}}catch(e){{}}
}}
setInterval(refreshNotes,2500); window.onload=refreshNotes;

async function fetchFormats(){{
  const url=document.getElementById('vurl').value.trim();
  const sel=document.getElementById('vfmt'); const status=document.getElementById('vstatus');
  if(!url){{ status.textContent="يرجى إدخال رابط الفيديو"; return; }}
  sel.innerHTML="<option>جاري التحميل...</option>"; status.textContent="جاري جلب الجودات المتاحة...";
  try{{
    const r=await fetch('/video/formats',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:'url='+encodeURIComponent(url)}})
    const data=await r.json(); sel.innerHTML='<option value="">اختر الجودة</option>';
    if(!data.ok){{ status.textContent='خطأ: '+data.error; return; }}
    for(const f of data.formats){{ const o=document.createElement('option'); o.value=f.format_id; o.text=f.label; sel.appendChild(o); }}
    status.textContent=`تم العثور على ${{data.formats.length}} جودة متاحة`;
  }}catch(e){{ status.textContent='فشل: '+e.message; sel.innerHTML='<option>فشل جلب الجودات</option>'; }}
}}
async function downloadVideo(){{
  const url=document.getElementById('vurl').value.trim();
  const fmt=document.getElementById('vfmt').value;
  const status=document.getElementById('vstatus');
  if(!url||!fmt){{ status.textContent='يرجى اختيار الجودة'; return; }}
  status.textContent='جاري التنزيل... انتظر حتى الاكتمال';
  try{{
    const r=await fetch('/video/download',{{method:'POST',headers:{{'Content-Type':'application/x-www-form-urlencoded'}},body:'url='+encodeURIComponent(url)+'&format_id='+encodeURIComponent(fmt)}})
    status.innerHTML=await r.text();
  }}catch(e){{ status.textContent='فشل التنزيل: '+e.message; }}
}}
</script></head>
<body>
<div class="wrap">

  <div class="card kash-card">
    <div class="kash-title">⬇️ أداة تنزيل الفيديوهات (كشميري)</div>
    <div class="row">
      <input id="vurl" type="text" placeholder="ضع رابط الفيديو (YouTube, Facebook, Instagram, Twitter, TikTok...)"/>
      <button class="kash-btn" onclick="fetchFormats()">🔍 جلب الجودات</button>
    </div>
    <select id="vfmt"><option value="">اختر الجودة المطلوبة</option></select>
    <button class="kash-btn" onclick="downloadVideo()">📥 تنزيل الفيديو</button>
    <div id="vstatus" class="info-box">
      <strong>ℹ️ معلومات مهمة:</strong><br>
      • يتم استخدام كوكيز المتصفح تلقائيًا (Chrome/Firefox/Edge/Brave)<br>
      • إن فشل التحميل، سيتم المحاولة مع بدائل Invidious تلقائيًا<br>
      • لا حاجة لرفع ملف كوكيز، كل شيء تلقائي!
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <h2>🟣 شات بسيط</h2>
      <form onsubmit="sendNote(event)">
        <input id="msgbox" type="text" placeholder="اكتب رسالة أو نوت..."/>
        <button class="btn" type="submit">إرسال</button>
      </form>
      <div id="messages"></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
        <a class="btn" href="/download/notes.txt">تحميل كل الشات</a>
        <form action="/clear_notes" method="post"><button class="btn" type="submit">مسح الشات</button></form>
      </div>
    </div>

    <div class="card">
      <h2>⏫ رفع ملفات / تورنت</h2>
      <form onsubmit="uploadWithProgress(event)">
        <input id="fileInput" type="file" required/>
        <div class="progress-bg"><div id="bar" class="progress-fg">0%</div></div>
        <button class="btn" type="submit">رفع ملف</button>
      </form>
      <form action="/upload_torrent" method="post" enctype="multipart/form-data" style="margin-top:6px">
        <input name="file" type="file" accept=".torrent"/>
        <button class="btn" type="submit">رفع تورنت (بدء تلقائي)</button>
      </form>
      <h3>🎛 تحكم التورنت</h3>
      <ul class="files">{torrent_items}</ul>
    </div>
  </div>

  <div class="card">
    <h2>📚 الملفات المحفوظة</h2>
    <ul class="files">{file_items}</ul>
    <form action="/clear_files" method="post"><button class="btn" type="submit">مسح كل الملفات (عدا الشات)</button></form>
  </div>

  <div class="card" style="text-align:center">
    <a class="btn" href="/admin">🛠 دخول الإدارة</a>
  </div>

</div>
</body></html>
"""
    return HTMLResponse(html)

# Chat endpoints
@app.get("/notes_json")
def notes_json():
    return JSONResponse({"notes": get_saved_notes()})

@app.post("/note")
def add_note(msg: str = Form(...)):
    save_note(msg)
    return JSONResponse({"ok": True})

@app.post("/clear_notes")
def clear_notes():
    if os.path.isfile(NOTES_FILE):
        os.remove(NOTES_FILE)
    return HTMLResponse("تم مسح كل الشات! <a href='/'>رجوع</a>")

# File management
@app.post("/upload")
async def upload(file: UploadFile = File(...)):
    dest = os.path.join(UPLOAD_DIR, file.filename)
    with open(dest, "wb") as f:
        while True:
            chunk = await file.read(1024 * 1024 * 8)
            if not chunk:
                break
            f.write(chunk)
    return HTMLResponse("<meta http-equiv='refresh' content='0; url=/' />")

@app.get("/download/{file_name}")
def download(file_name: str):
    path = os.path.join(UPLOAD_DIR, file_name)
    if os.path.isfile(path):
        return FileResponse(path, filename=file_name)
    return HTMLResponse("لم يتم العثور على الملف! <a href='/'>رجوع</a>", status_code=404)

@app.get("/delete/{file_name}")
def delete(file_name: str):
    path = os.path.join(UPLOAD_DIR, file_name)
    if os.path.isfile(path):
        os.remove(path)
        return HTMLResponse("تم حذف الملف! <a href='/'>رجوع</a>")
    return HTMLResponse("الملف غير موجود! <a href='/'>رجوع</a>", status_code=404)

@app.get("/send_to_tg/{file_name}")
def send_to_tg(file_name: str):
    path = os.path.join(UPLOAD_DIR, file_name)
    if os.path.isfile(path):
        try:
            send_file_to_telegram(path)
            return HTMLResponse("تم إرسال الملف إلى تليجرام! <a href='/'>رجوع</a>")
        except Exception as e:
            return HTMLResponse(f"فشل الإرسال: {e} <a href='/'>رجوع</a>", status_code=500)
    return HTMLResponse("الملف غير موجود! <a href='/'>رجوع</a>", status_code=404)

@app.post("/clear_files")
def clear_files():
    removed = 0
    for root, _, files in os.walk(UPLOAD_DIR):
        for file in files:
            if file == os.path.basename(NOTES_FILE):
                continue
            try:
                os.remove(os.path.join(root, file))
                removed += 1
            except Exception:
                pass
    return HTMLResponse(f"تم حذف {removed} ملف. <a href='/'>رجوع</a>")

# Torrent management
@app.post("/upload_torrent")
async def upload_torrent(file: UploadFile = File(...)):
    ensure_aria2_rpc()
    dest = os.path.join(UPLOAD_DIR, file.filename)
    with open(dest, "wb") as f:
        while True:
            chunk = await file.read(1024 * 1024 * 8)
            if not chunk:
                break
            f.write(chunk)
    
    with open(dest, "rb") as tf:
        b64 = base64.b64encode(tf.read()).decode()
    
    try:
        result = aria2_call("aria2.addTorrent", [b64, [], {"dir": UPLOAD_DIR}])
        gid = result if isinstance(result, str) else result[0]
        save_gid(file.filename, gid)
    except Exception as e:
        return HTMLResponse(f"خطأ aria2: {e} <a href='/'>رجوع</a>", status_code=500)
    
    return HTMLResponse("<meta http-equiv='refresh' content='0; url=/' />")

@app.get("/torrent_pause/{gid}")
def torrent_pause(gid: str):
    try:
        aria2_call("aria2.pause", [gid])
        return HTMLResponse("تم إيقاف التورنت مؤقتاً! <a href='/'>رجوع</a>")
    except Exception as e:
        return HTMLResponse(f"خطأ: {e} <a href='/'>رجوع</a>", status_code=500)

@app.get("/torrent_resume/{gid}")
def torrent_resume(gid: str):
    try:
        aria2_call("aria2.unpause", [gid])
        return HTMLResponse("تم استئناف التورنت! <a href='/'>رجوع</a>")
    except Exception as e:
        return HTMLResponse(f"خطأ: {e} <a href='/'>رجوع</a>", status_code=500)

@app.get("/torrent_remove/{gid}")
def torrent_remove(gid: str):
    try:
        aria2_call("aria2.remove", [gid])
        return HTMLResponse("تم إيقاف التورنت! <a href='/'>رجوع</a>")
    except Exception as e:
        return HTMLResponse(f"خطأ: {e} <a href='/'>رجوع</a>", status_code=500)

# Admin panel
@app.get("/admin", response_class=HTMLResponse)
def admin_login(admin_session: str = Cookie(None)):
    if admin_session == "logged_in":
        return admin_dashboard()
    return HTMLResponse("""
<!DOCTYPE html><html lang="ar"><head><meta charset="utf-8">
<title>دخول الإدارة</title>
<style>
body{font-family:Arial,sans-serif;background:#f5f5f5;display:flex;justify-content:center;align-items:center;height:100vh;margin:0}
.login{background:#fff;padding:40px;border-radius:10px;box-shadow:0 4px 15px rgba(0,0,0,0.1);text-align:center}
input{padding:12px;margin:10px 0;width:220px;border:1px solid #ddd;border-radius:5px}
button{background:#007bff;color:#fff;padding:12px 20px;border:none;border-radius:5px;cursor:pointer}
button:hover{background:#0056b3}
</style></head><body>
<div class="login">
  <h2>🛠 دخول لوحة الإدارة</h2>
  <form action="/admin_login" method="post">
    <input name="username" type="text" placeholder="اسم المستخدم (محمد)" required>
    <br><button type="submit">دخول</button>
  </form>
</div>
</body></html>
""")

@app.post("/admin_login")
def admin_login_post(username: str = Form(...)):
    if username == ADMIN_USER:
        resp = RedirectResponse(url="/admin", status_code=302)
        resp.set_cookie("admin_session", "logged_in", max_age=86400)
        return resp
    return HTMLResponse("اسم المستخدم خاطئ! <a href='/admin'>رجوع</a>", status_code=403)

@app.get("/admin/logout")
def admin_logout():
    resp = RedirectResponse(url="/admin", status_code=302)
    resp.delete_cookie("admin_session")
    return resp

def admin_dashboard():
    s = get_system_stats()
    files_count = len([f for f in os.listdir(UPLOAD_DIR) if not f.startswith(".")])
    gids_count = len(load_gids())
    return HTMLResponse(f"""
<!DOCTYPE html><html lang="ar"><head><meta charset="utf-8">
<title>لوحة التحكم VIP</title>
<style>
body{{font-family:'Cairo',Arial,sans-serif;margin:0;background:#f8f9fa;color:#333}}
.header{{background:#007bff;color:#fff;padding:15px 20px;display:flex;justify-content:space-between;align-items:center}}
.container{{max-width:1200px;margin:20px auto;padding:0 20px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:20px;margin:20px 0}}
.card{{background:#fff;padding:20px;border-radius:10px;box-shadow:0 2px 10px rgba(0,0,0,0.1)}}
.stat{{text-align:center;padding:15px}}
.stat-value{{font-size:2em;font-weight:bold;color:#007bff}}
</style></head><body>
<div class="header">
  <h1>🛠 لوحة التحكم VIP</h1>
  <div><span>مرحباً {ADMIN_USER}</span> — <a href="/admin/logout" style="color:#fff">خروج</a></div>
</div>
<div class="container">
  <div class="grid">
    <div class="card stat"><div>CPU</div><div class="stat-value">{s['cpu']}%</div></div>
    <div class="card stat"><div>RAM</div><div class="stat-value">{s['memory']}%</div></div>
    <div class="card stat"><div>Disk</div><div class="stat-value">{s['disk_used']}% (Free {s['disk_free']} GB)</div></div>
    <div class="card stat"><div>Files</div><div class="stat-value">{files_count}</div></div>
    <div class="card stat"><div>Torrents</div><div class="stat-value">{gids_count}</div></div>
  </div>
</div>
</body></html>
""")

# Video download endpoints
@app.post("/video/formats")
def video_formats(url: str = Form(...)):
    """Get available video formats with multiple fallback strategies"""
    # Try yt-dlp first
    try:
        info = _probe_video_info(url)
        formats = info.get("formats", []) or []
        
        out, seen = [], set()
        for f in formats:
            fid = f.get("format_id")
            if not fid or fid in seen:
                continue
            seen.add(fid)
            out.append({"format_id": fid, "label": _format_label(f)})
        
        if out:
            return JSONResponse({"ok": True, "formats": out[:100]})
    except Exception as e:
        print(f"yt-dlp extraction failed: {e}")
    
    # Fallback to Invidious
    try:
        video_id = extract_yt_id(url)
        if video_id:
            streams = inv_list_streams(video_id)
            if streams:
                formats = [{"format_id": s["fid"], "label": s["label"]} for s in streams]
                return JSONResponse({"ok": True, "formats": formats})
    except Exception as e:
        print(f"Invidious fallback failed: {e}")
    
    return JSONResponse({"ok": False, "error": "لم يتم العثور على جودات متاحة. جرب رابط آخر أو تأكد من الاتصال بالإنترنت."})

@app.post("/video/download")
def video_download(url: str = Form(...), format_id: str = Form(...)):
    """Download video with multiple fallback strategies"""
    try:
        if format_id.startswith("inv:"):
            # Invidious download
            filepath = inv_download_stream(format_id, UPLOAD_DIR)
            filename = os.path.basename(filepath)
            return HTMLResponse(f"""
                ✅ تم التنزيل بنجاح!<br><br>
                <a href='/download/{filename}' style='color:#4CAF50;font-weight:bold'>📥 تحميل الملف: {filename}</a><br><br>
                <a href='/'>رجوع للصفحة الرئيسية</a>
            """)
        else:
            # yt-dlp download
            outtmpl = os.path.join(UPLOAD_DIR, "%(title)s-%(id)s.%(ext)s")
            _download_video_direct(url, format_id or "best", outtmpl)
            
            # Get latest file
            files = [os.path.join(UPLOAD_DIR, f) for f in os.listdir(UPLOAD_DIR) if os.path.isfile(os.path.join(UPLOAD_DIR, f))]
            if files:
                latest = max(files, key=os.path.getmtime)
                filename = os.path.basename(latest)
                return HTMLResponse(f"""
                    ✅ تم التنزيل بنجاح!<br><br>
                    <a href='/download/{filename}' style='color:#4CAF50;font-weight:bold'>📥 تحميل الملف: {filename}</a><br><br>
                    <a href='/'>رجوع للصفحة الرئيسية</a>
                """)
            else:
                raise RuntimeError("لم يتم العثور على الملف المحمّل")
                
    except Exception as e:
        return HTMLResponse(f"""
            ❌ فشل التنزيل: {str(e)}<br><br>
            <strong>الحلول الممكنة:</strong><br>
            • تأكد من صحة الرابط<br>
            • جرب جودة أخرى<br>
            • بعض الفيديوهات محمية ولا يمكن تنزيلها<br><br>
            <a href='/'>رجوع للصفحة الرئيسية</a>
        """, status_code=500)

if __name__ == "__main__":
    import uvicorn
    print("Starting VIP Panel with Kashmir Video Downloader...")
    print("Server will run on: http://0.0.0.0:8080")
    uvicorn.run(app, host="0.0.0.0", port=8080)
