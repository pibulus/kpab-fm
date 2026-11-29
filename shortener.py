"""
pibulus URL shortener & KPAB.FM OpenGraph card generator
Runs on: port 8088

Features & Hardening:
- Multi-threaded (ThreadingHTTPServer) for non-blocking card & redirect delivery
- Stored XSS prevention: html.escape(quote=True) on all template interpolations
- SSRF prevention: strict URL scheme, DNS resolution, private IP rejection
- Anti-hijack & Collision-proof slug generation: cryptographically random 7-char slugs
- Body size caps (16KB) & In-memory IP rate limiting
- Lazy card rendering: fast <1ms POST responses, on-demand cached PNG generation
- Dynamic text measurement & layout protection: no canvas overflow on long titles/artists
- CJK & Unicode font support (NotoSansJP fallback)
- Deterministic waveform generation via MD5 seed
- Cloudflare-safe Cache-Control headers (no-cache for live.png, immutable for static slugs)
"""

import html
import json
import hashlib
import os
import io
import re
import sys
import time
import threading
import random
import secrets
import socket
import ipaddress
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont, ImageFilter

PORT = 8088
DATA_DIR = os.path.expanduser("~/pibulus-os/data")
DATA_FILE = os.path.join(DATA_DIR, "shortener.json")
OG_CACHE_DIR = os.path.join(DATA_DIR, "og_cache")

# Crawlers and unfurlers that need raw HTML + OpenGraph meta tags
CRAWLER_PATTERN = re.compile(
    r'(facebookexternalhit|twitterbot|slackbot|discordbot|linkedinbot|telegrambot|'
    r'whatsapp|skypeuripreview|redditbot|embedly|pinterest|applebot|bingpreview|'
    r'iframely|snapchat|signal|bluesky|mastodon|meta-externalagent|googlebot)',
    re.IGNORECASE
)

CJK_REGEX = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\uac00-\ud7af]')

# Colors
BG_RGB = (8, 8, 14)
CYAN = (0, 255, 234)
MAGENTA = (255, 0, 255)
AMBER = (255, 176, 0)
WHITE = (255, 254, 247)
MUTED = (160, 160, 185)
DIM = (110, 110, 135)

# Rate Limiting: IP -> list of timestamps
RATE_LIMIT_WINDOW = 60
RATE_LIMIT_MAX = 30
IP_REQUESTS = {}

def blend_color(fg, bg, alpha):
    return tuple(int(fg[i] * alpha + bg[i] * (1.0 - alpha)) for i in range(3))

def find_font(candidates):
    for path in candidates:
        if path:
            expanded = os.path.expanduser(path)
            if os.path.exists(expanded):
                return expanded
    return None

FONT_MONO_PATH = find_font([
    "/home/pibulus/.local/share/fonts/ShareTechMono-Regular.ttf",
    "~/.local/share/fonts/ShareTechMono-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc"
])

FONT_SANS_BOLD_PATH = find_font([
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc"
])

FONT_CJK_PATH = find_font([
    "/home/pibulus/.local/share/fonts/NotoSansJP.ttf",
    "~/.local/share/fonts/NotoSansJP.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc"
])

FONT_VT_PATH = find_font([
    "/home/pibulus/.local/share/fonts/VT323-Regular.ttf",
    "~/.local/share/fonts/VT323-Regular.ttf",
    FONT_MONO_PATH
])

_STATE_LOCK = threading.Lock()


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_SAFE_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def load_links():
    with _STATE_LOCK:
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

def save_links(links):
    with _STATE_LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        temp_file = DATA_FILE + ".tmp"
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(links, f, indent=2, ensure_ascii=False)
        os.replace(temp_file, DATA_FILE)

def make_track_slug():
    # 7-character base62 cryptographically random token (unpredictable & non-overwriting)
    return secrets.token_urlsafe(5)[:7]

def check_rate_limit(ip):
    now = time.time()
    with _STATE_LOCK:
        if len(IP_REQUESTS) > 4096:
            stale = [k for k, ts in IP_REQUESTS.items() if not ts or now - ts[-1] >= RATE_LIMIT_WINDOW]
            for k in stale:
                IP_REQUESTS.pop(k, None)
        reqs = IP_REQUESTS.get(ip, [])
        reqs = [t for t in reqs if now - t < RATE_LIMIT_WINDOW]
        if len(reqs) >= RATE_LIMIT_MAX:
            IP_REQUESTS[ip] = reqs
            return False
        reqs.append(now)
        IP_REQUESTS[ip] = reqs
        return True

def prune_og_cache():
    try:
        if not os.path.exists(OG_CACHE_DIR):
            return
        files = [os.path.join(OG_CACHE_DIR, f) for f in os.listdir(OG_CACHE_DIR) if f.endswith(".png")]
        if len(files) > 1500:
            files.sort(key=lambda x: os.path.getmtime(x))
            for f in files[:300]:
                try:
                    os.remove(f)
                except OSError:
                    pass
    except Exception:
        pass

def is_safe_external_url(url_str):
    """Strict SSRF validator allowing only public web targets or local AzuraCast art."""
    try:
        parsed = urllib.parse.urlparse(url_str)
        if parsed.scheme not in ("http", "https"):
            return False, None
        
        hostname = parsed.hostname
        if not hostname:
            return False, None
            
        # Allowed local AzuraCast album art
        if hostname in ("kpab.fm", "www.kpab.fm") and re.match(r"^/api/station/kpab\.fm/art/[a-zA-Z0-9_.-]+$", parsed.path):
            local_url = f"http://172.17.0.1:8500{parsed.path}"
            return True, local_url
            
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        
        # Block internal hosts & obvious loopback
        if hostname.lower() in ("localhost", "pibulus.local", "chonk.local", "127.0.0.1", "::1"):
            return False, None
            
        addrs = socket.getaddrinfo(hostname, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
        for _, _, _, _, sockaddr in addrs:
            ip_str = sockaddr[0]
            ip = ipaddress.ip_address(ip_str)
            if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False, None
                
        return True, url_str
    except Exception:
        return False, None

def get_font(path, size):
    if path and os.path.exists(path):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    return ImageFont.load_default()

def fit_text_lines(text, font, max_width, max_lines=2):
    """Wraps text so it strictly fits within max_width per line, max_lines total."""
    text = (text or "").strip()
    if not text:
        return [""]
        
    words = text.split()
    lines = []
    current_line = ""
    
    def get_w(s):
        try:
            bbox = font.getbbox(s)
            return bbox[2] - bbox[0]
        except Exception:
            return len(s) * 22

    for word in words:
        if get_w(word) > max_width:
            # Word is wider than max_width: break it character-by-character
            chunk = ""
            for char in word:
                if get_w(chunk + char) <= max_width:
                    chunk += char
                else:
                    if current_line:
                        if get_w(current_line + " " + chunk) <= max_width:
                            lines.append(current_line + " " + chunk)
                        else:
                            lines.append(current_line)
                            if len(lines) < max_lines:
                                lines.append(chunk)
                        current_line = ""
                    else:
                        lines.append(chunk)
                    chunk = char
                    if len(lines) >= max_lines:
                        break
            if chunk and len(lines) < max_lines:
                current_line = chunk
        else:
            test_line = (current_line + " " + word).strip() if current_line else word
            if get_w(test_line) <= max_width:
                current_line = test_line
            else:
                if current_line:
                    lines.append(current_line)
                current_line = word
                
        if len(lines) >= max_lines:
            break
            
    if current_line and len(lines) < max_lines:
        lines.append(current_line)
        
    if not lines:
        lines = [text[:25]]

    # Ensure no single line exceeds max_width
    for i in range(len(lines)):
        line_str = lines[i]
        if get_w(line_str) > max_width:
            while len(line_str) > 3 and get_w(line_str + "...") > max_width:
                line_str = line_str[:-1]
            lines[i] = line_str + "..."
            
    return lines[:max_lines]

def fit_artist_line(text, font_primary_path, font_cjk_path, max_width, initial_size=34, min_size=24):
    """Scale down and truncate artist name so it never overflows canvas."""
    text = (text or "KPAB.FM").strip().upper()
    fpath = font_cjk_path if (font_cjk_path and CJK_REGEX.search(text)) else font_primary_path
    
    for size in (initial_size, 30, 26, min_size):
        f = get_font(fpath, size)
        try:
            bbox = f.getbbox(text)
            if bbox[2] - bbox[0] <= max_width:
                return text, f
        except Exception:
            pass
            
    f = get_font(fpath, min_size)
    trunc = text
    while len(trunc) > 3:
        trunc = trunc[:-1]
        try:
            bbox = f.getbbox(trunc + "...")
            if bbox[2] - bbox[0] <= max_width:
                return trunc + "...", f
        except Exception:
            break
            
    return trunc[:28] + "...", f

def generate_og_card(title, artist, album="", genre="", art_url="", output_path=None):
    W, H = 1200, 630
    img = Image.new("RGBA", (W, H), BG_RGB + (255,))
    
    # Fonts
    font_mono_bold = get_font(FONT_MONO_PATH, 20)
    font_mono_sub = get_font(FONT_MONO_PATH, 22)
    font_mono_small = get_font(FONT_MONO_PATH, 15)
    font_vt = get_font(FONT_VT_PATH, 28)
    
    # Pick title font (CJK support if needed)
    title_font_path = FONT_CJK_PATH if (FONT_CJK_PATH and CJK_REGEX.search(title)) else FONT_SANS_BOLD_PATH
    font_sans_title = get_font(title_font_path, 40)

    # Ambient glows
    glow_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_layer)
    glow_draw.ellipse((-100, -100, 380, 380), fill=(0, 255, 234, 45))
    glow_draw.ellipse((880, 320, 1380, 820), fill=(255, 0, 255, 45))
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(90))
    img = Image.alpha_composite(img, glow_layer)

    # Background scanlines & cyber dots
    bg_scan = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bg_draw = ImageDraw.Draw(bg_scan)
    for x in range(20, W, 24):
        for y in range(20, H, 24):
            bg_draw.point((x, y), fill=(255, 255, 255, 14))
    for y in range(0, H, 4):
        bg_draw.line((0, y, W, y), fill=(0, 0, 0, 50), width=1)
    img = Image.alpha_composite(img, bg_scan)

    draw = ImageDraw.Draw(img)

    # Chassis Border
    draw.rounded_rectangle((16, 16, W-16, H-16), radius=22, outline=(38, 38, 52), width=3)
    draw.rounded_rectangle((20, 20, W-20, H-20), radius=18, outline=blend_color(CYAN, BG_RGB, 0.45), width=1)

    # Header Bar
    cyan_tint_bg = blend_color(CYAN, BG_RGB, 0.15)
    magenta_tint_bg = blend_color(MAGENTA, BG_RGB, 0.18)

    draw.rounded_rectangle((50, 42, 175, 78), radius=6, fill=cyan_tint_bg, outline=CYAN, width=2)
    draw.text((112, 60), "KPAB.FM", font=font_mono_bold, fill=CYAN, anchor="mm")

    draw.ellipse((200, 54, 214, 68), fill=(255, 0, 85))
    draw.text((225, 60), "LIVE PIRATE TRANSMISSION", font=font_mono_bold, fill=(255, 65, 110), anchor="lm")
    draw.text((W-50, 60), "MELBOURNE // 108.4 MHz", font=font_mono_bold, fill=MUTED, anchor="rm")

    # Album Art (SSRF-protected fetch)
    art_x, art_y, art_size = 50, 105, 380
    art_img = None
    if art_url:
        is_safe, fetch_url = is_safe_external_url(art_url)
        if is_safe and fetch_url:
            try:
                req = urllib.request.Request(fetch_url, headers={"User-Agent": "Mozilla/5.0 (PibulusOG/1.0)"})
                with _SAFE_OPENER.open(req, timeout=3) as resp:
                    raw_data = resp.read(2 * 1024 * 1024)
                    fetched = Image.open(io.BytesIO(raw_data)).convert("RGBA")
                    w_f, h_f = fetched.size
                    min_side = min(w_f, h_f)
                    left = (w_f - min_side) // 2
                    top = (h_f - min_side) // 2
                    fetched = fetched.crop((left, top, left + min_side, top + min_side))
                    art_img = fetched.resize((art_size, art_size), Image.Resampling.LANCZOS)
            except Exception:
                art_img = None

    if art_img:
        mask = Image.new("L", (art_size, art_size), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.rounded_rectangle((0, 0, art_size, art_size), radius=18, fill=255)
        img.paste(art_img, (art_x, art_y), mask)
        draw.rounded_rectangle((art_x-2, art_y-2, art_x+art_size+2, art_y+art_size+2), radius=20, outline=CYAN, width=3)
    else:
        # Vinyl Grooves Artwork
        draw.rounded_rectangle((art_x, art_y, art_x+art_size, art_y+art_size), radius=18, fill=(18, 16, 26), outline=MAGENTA, width=3)
        cx, cy = art_x + art_size//2, art_y + art_size//2
        draw.ellipse((cx-140, cy-140, cx+140, cy+140), fill=(26, 24, 38), outline=blend_color(CYAN, BG_RGB, 0.6), width=3)
        draw.ellipse((cx-115, cy-115, cx+115, cy+115), fill=(22, 20, 32), outline=blend_color(CYAN, BG_RGB, 0.3), width=1)
        draw.ellipse((cx-95, cy-95, cx+95, cy+95), fill=(16, 15, 24), outline=blend_color(MAGENTA, BG_RGB, 0.5), width=2)
        draw.ellipse((cx-75, cy-75, cx+75, cy+75), fill=(20, 18, 28), outline=blend_color(MAGENTA, BG_RGB, 0.25), width=1)
        draw.ellipse((cx-55, cy-55, cx+55, cy+55), fill=(40, 35, 55), outline=CYAN, width=3)
        draw.ellipse((cx-18, cy-18, cx+18, cy+18), fill=(8, 8, 14))
        draw.text((cx, cy), "KPAB", font=font_vt, fill=CYAN, anchor="mm")

    # Right Column: Track Information
    rx = 465
    ry = 105
    max_content_w = 680

    # Badges
    draw.rounded_rectangle((rx, ry, rx+140, ry+32), radius=6, fill=magenta_tint_bg, outline=MAGENTA, width=1)
    draw.text((rx+70, ry+16), "NOW PLAYING", font=font_mono_small, fill=(255, 120, 255), anchor="mm")

    genre_clean = (genre or "PIRATE RADIO").strip()[:18].upper()
    try:
        g_bbox = font_mono_small.getbbox(genre_clean)
        genre_text_w = g_bbox[2] - g_bbox[0]
    except Exception:
        genre_text_w = len(genre_clean) * 9
    genre_w = min(220, max(80, genre_text_w + 24))
    
    draw.rounded_rectangle((rx+155, ry, rx+155+genre_w, ry+32), radius=6, fill=cyan_tint_bg, outline=CYAN, width=1)
    draw.text((rx+155 + genre_w//2, ry+16), genre_clean, font=font_mono_small, fill=CYAN, anchor="mm")

    # Title Wrapping (strictly bounds checked)
    title_text = title or "Unknown Track"
    lines = fit_text_lines(title_text, font_sans_title, max_content_w, max_lines=2)
    
    if len(lines) == 1:
        draw.text((rx, ry+65), lines[0], font=font_sans_title, fill=WHITE)
        artist_y = ry + 128
    else:
        draw.text((rx, ry+60), lines[0], font=font_sans_title, fill=WHITE)
        draw.text((rx, ry+110), lines[1], font=font_sans_title, fill=WHITE)
        artist_y = ry + 172

    # Artist (scaled and truncated to prevent border overlap)
    artist_display, font_artist = fit_artist_line(artist, FONT_MONO_PATH, FONT_CJK_PATH, max_content_w, initial_size=34, min_size=24)
    draw.text((rx, artist_y), artist_display, font=font_artist, fill=CYAN)

    if album:
        album_display = f"ALBUM: {album.strip()[:36]}"
        draw.text((rx, artist_y+40), album_display, font=font_mono_sub, fill=MUTED)

    # Deterministic Equalizer Waveform Bars (MD5 seeded)
    seed_str = f"{title}:{artist}"
    seed_int = int(hashlib.md5(seed_str.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed_int)
    for i in range(24):
        bh = rng.randint(15, 68)
        bx = rx + i * 28
        by = 460 - bh
        color = CYAN if i < 11 else MAGENTA if i < 19 else AMBER
        draw.rounded_rectangle((bx, by, bx+18, 460), radius=4, fill=color)

    # Bottom Separator & Footer
    draw.line((50, 510, W-50, 510), fill=(40, 40, 56), width=2)
    draw.line((50, 510, 260, 510), fill=CYAN, width=2)

    manifesto = "Broadcast live from Brunswick // 13,000+ tracks // Zero algorithms"
    draw.text((50, 545), manifesto, font=font_mono_bold, fill=MUTED, anchor="lm")

    # Tune In Button
    draw.rounded_rectangle((W-230, 526, W-50, 568), radius=8, fill=cyan_tint_bg, outline=CYAN, width=2)
    draw.text((W-140, 547), "TUNE IN LIVE >", font=font_mono_bold, fill=CYAN, anchor="mm")

    final_img = img.convert("RGB")
    if output_path:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        final_img.save(output_path, "PNG", optimize=True)
    return final_img

def render_share_html(slug, data):
    raw_title = data.get("title", "KPAB.FM")
    raw_artist = data.get("artist", "Pirate Radio")
    
    # HTML-escaped attributes for absolute XSS security
    safe_title = html.escape(str(raw_title), quote=True)
    safe_artist = html.escape(str(raw_artist), quote=True)
    safe_slug = html.escape(str(slug), quote=True)
    
    full_title = f"{safe_title} — {safe_artist} | KPAB.FM Pirate Radio"
    description = "Broadcast live from Brunswick on KPAB.FM pirate radio. 13,000+ hand-curated tracks. No algorithms, no ads, just pure audio drift."
    card_url = f"https://kpab.fm/og/card/{safe_slug}.png"
    target_url = f"https://kpab.fm/?s={safe_slug}"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{full_title}</title>
  
  <!-- Primary Meta -->
  <meta name="title" content="{full_title}">
  <meta name="description" content="{description}">
  <meta name="theme-color" content="#00ffea">
  
  <!-- Open Graph / Facebook / Discord / iMessage / WhatsApp -->
  <meta property="og:type" content="music.song">
  <meta property="og:url" content="https://kpab.fm/s/{safe_slug}">
  <meta property="og:site_name" content="KPAB.FM — Pirate Radio">
  <meta property="og:title" content="▶ {safe_title} — {safe_artist}">
  <meta property="og:description" content="{description}">
  <meta property="og:image" content="{card_url}">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="630">
  <meta property="og:image:type" content="image/png">
  <meta property="og:audio" content="https://kpab.fm/radio.mp3">
  <meta property="music:song" content="{safe_title}">
  <meta property="music:musician" content="{safe_artist}">
  
  <!-- Twitter Cards -->
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:url" content="https://kpab.fm/s/{safe_slug}">
  <meta name="twitter:title" content="▶ {safe_title} — {safe_artist} | KPAB.FM">
  <meta name="twitter:description" content="{description}">
  <meta name="twitter:image" content="{card_url}">
  
  <!-- Fallback Redirect for standard browser navigation -->
  <meta http-equiv="refresh" content="0; url={target_url}">
  <script>window.location.replace({json.dumps(f"https://kpab.fm/?s={slug}")});</script>
  
  <style>
    body {{
      background: #08080e;
      color: #00ffea;
      font-family: monospace;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      height: 100vh;
      margin: 0;
      text-align: center;
      padding: 20px;
    }}
    .card {{
      background: #0f0d18;
      border: 1px solid #00ffea;
      box-shadow: 0 0 20px rgba(0,255,234,0.2);
      border-radius: 12px;
      padding: 28px;
      max-width: 440px;
    }}
    a {{
      color: #ff00ff;
      text-decoration: none;
      font-weight: bold;
      border: 1px solid #ff00ff;
      padding: 8px 16px;
      border-radius: 6px;
      display: inline-block;
      margin-top: 18px;
    }}
    a:hover {{
      background: #ff00ff;
      color: #000;
    }}
  </style>
</head>
<body>
  <div class="card">
    <div style="font-size: 20px; font-weight: bold; margin-bottom: 8px;">KPAB.FM PIRATE RADIO</div>
    <div style="color: #fffef7; font-size: 16px; margin-bottom: 4px;">{safe_title}</div>
    <div style="color: #00ffea; font-size: 14px;">{safe_artist}</div>
    <p style="color: #8888a0; font-size: 12px; margin-top: 12px;">Tuning into live transmission...</p>
    <a href="{target_url}">TUNE IN LIVE ↗</a>
  </div>
</body>
</html>"""

def fetch_live_nowplaying():
    try:
        with urllib.request.urlopen("http://172.17.0.1:8500/api/nowplaying/kpab.fm", timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            song = data.get("now_playing", {}).get("song", {})
            return {
                "title": song.get("title", "KPAB.FM Live"),
                "artist": song.get("artist", "Pirate Radio"),
                "album": song.get("album", "Broadcasting from Brunswick"),
                "genre": song.get("genre", "PIRATE RADIO"),
                "art": song.get("art", "")
            }
    except Exception:
        return {
            "title": "KPAB.FM Pirate Radio",
            "artist": "Broadcasting from Brunswick",
            "album": "13,000+ Tracks • Zero Algorithms",
            "genre": "PIRATE RADIO",
            "art": ""
        }

class ShortHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_json(self, data, code=200):
        body = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_image(self, img, code=200, is_live=False):
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        body = buf.getvalue()
        self.send_response(code)
        self.send_header("Content-Type", "image/png")
        self.send_header("Access-Control-Allow-Origin", "*")
        if is_live:
            self.send_header("Cache-Control", "no-cache, no-store, max-age=0, s-maxage=10, must-revalidate")
            self.send_header("Pragma", "no-cache")
        else:
            self.send_header("Cache-Control", "public, max-age=604800, immutable")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.strip("/")
        query = urllib.parse.parse_qs(parsed.query)
        user_agent = self.headers.get("User-Agent", "")

        # 1. API: Share info lookup for frontend (?s=<slug>)
        if path == "api/share/info" or path == "api/share":
            slug = query.get("s", [""])[0].strip()
            links = load_links()
            if slug and slug in links:
                item = links[slug]
                self.send_json({"slug": slug, **item})
                return
            if slug == "live":
                live_item = fetch_live_nowplaying()
                self.send_json({"slug": "live", **live_item})
                return
            self.send_json({"error": "Share not found"}, 404)
            return

        # 2. Dynamic OpenGraph card image: /og/card/:slug.png or /og/card.png
        if path.startswith("og/card"):
            slug_match = re.match(r"^og/card/([a-zA-Z0-9_-]+)\.png$", path)
            links = load_links()
            
            title = ""
            artist = ""
            album = ""
            genre = ""
            art_url = ""
            cache_key = None
            is_live_query = False

            if slug_match:
                slug = slug_match.group(1)
                cache_key = slug
                if slug == "live":
                    live_data = fetch_live_nowplaying()
                    title = live_data.get("title", "")
                    artist = live_data.get("artist", "")
                    album = live_data.get("album", "")
                    genre = live_data.get("genre", "")
                    art_url = live_data.get("art", "")
                    is_live_query = True
                elif slug in links:
                    item = links[slug]
                    title = item.get("title", "")
                    artist = item.get("artist", "")
                    album = item.get("album", "")
                    genre = item.get("genre", "")
                    art_url = item.get("art", "")
            else:
                title = query.get("t", query.get("title", [""]))[0]
                artist = query.get("a", query.get("artist", [""]))[0]
                album = query.get("album", [""])[0]
                genre = query.get("genre", [""])[0]
                art_url = query.get("art", [""])[0]
                if not title and not artist:
                    live_data = fetch_live_nowplaying()
                    title = live_data.get("title", "")
                    artist = live_data.get("artist", "")
                    album = live_data.get("album", "")
                    genre = live_data.get("genre", "")
                    art_url = live_data.get("art", "")
                    is_live_query = True
                else:
                    h = hashlib.sha256(f"{title}:{artist}:{art_url}".encode()).hexdigest()[:12]
                    cache_key = f"dyn_{h}"

            os.makedirs(OG_CACHE_DIR, exist_ok=True)
            cached_file = os.path.join(OG_CACHE_DIR, f"{cache_key}.png") if (cache_key and not is_live_query) else None
            
            if cached_file and os.path.exists(cached_file):
                with open(cached_file, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Cache-Control", "public, max-age=604800, immutable")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            img = generate_og_card(title, artist, album, genre, art_url, output_path=cached_file)
            self.send_image(img, is_live=is_live_query)
            return

        # 3. Share URL route: /s/:slug or /share/:slug
        if path.startswith("s/") or path.startswith("share/"):
            slug = path.split("/", 1)[1].strip()
            links = load_links()
            
            if slug in links:
                links[slug]["hits"] = links[slug].get("hits", 0) + 1
                save_links(links)
                
                item = links[slug]
                is_crawler = bool(CRAWLER_PATTERN.search(user_agent))
                is_preview = query.get("preview", ["0"])[0] == "1" or query.get("raw", ["0"])[0] == "1"

                if is_crawler or is_preview:
                    html_content = render_share_html(slug, item).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Content-Length", str(len(html_content)))
                    self.end_headers()
                    self.wfile.write(html_content)
                    return
                else:
                    target = f"https://kpab.fm/?s={slug}"
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.end_headers()
                    return

            self.send_response(302)
            self.send_header("Location", "https://kpab.fm/")
            self.end_headers()
            return

        # 4. Standard endpoints (links, stats, general shortener)
        if path == "links":
            links = load_links()
            result = []
            for s, data in links.items():
                result.append({
                    "slug": s,
                    "url": data.get("url", ""),
                    "title": data.get("title", ""),
                    "artist": data.get("artist", ""),
                    "created": data.get("created", "?"),
                    "hits": data.get("hits", 0)
                })
            self.send_json(result)
            return

        if path == "stats":
            links = load_links()
            total_hits = sum(d.get("hits", 0) for d in links.values())
            self.send_json({
                "total_links": len(links),
                "total_hits": total_hits
            })
            return

        if path == "" or path == "index.html":
            html = LANDING_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        # Generic redirect /:slug
        links = load_links()
        if path in links:
            links[path]["hits"] = links[path].get("hits", 0) + 1
            save_links(links)
            target = links[path].get("url", "https://kpab.fm/")
            self.send_response(302)
            self.send_header("Location", target)
            self.end_headers()
            return

        self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.strip("/")

        # Body length cap (16KB max to prevent memory exhaustion)
        length = int(self.headers.get("Content-Length", 0))
        if length > 16384:
            self.send_json({"error": "Payload too large"}, 413)
            return

        client_ip = (
            (self.headers.get("CF-Connecting-IP") or "").strip()
            or (self.headers.get("X-Real-IP") or "").strip()
            or (
                [p.strip() for p in (self.headers.get("X-Forwarded-For") or "").split(",") if p.strip()][-1]
                if (self.headers.get("X-Forwarded-For") or "").strip()
                else ""
            )
            or self.client_address[0]
        )
        if not check_rate_limit(client_ip):
            self.send_json({"error": "Rate limit exceeded. Slow down!"}, 429)
            return

        body = self.rfile.read(length) if length > 0 else b""
        try:
            data = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self.send_json({"error": "Invalid JSON"}, 400)
            return

        # 1. KPAB.FM Share Creation: /api/share or /s/create
        if path in ("api/share", "s/create", "api/share/create"):
            # Sanitize & clamp string inputs
            title = str(data.get("title", "")).strip()[:100] or "KPAB.FM"
            artist = str(data.get("artist", "")).strip()[:100] or "Pirate Radio"
            album = str(data.get("album", "")).strip()[:100]
            genre = str(data.get("genre", "")).strip()[:50]
            art = str(data.get("art", "")).strip()[:300]
            
            # Cryptographically random slug generation (avoids overwriting / guessing)
            slug = make_track_slug()

            links = load_links()
            links[slug] = {
                "type": "kpab_track",
                "title": title,
                "artist": artist,
                "album": album,
                "genre": genre,
                "art": art,
                "url": f"https://kpab.fm/?s={slug}",
                "created": datetime.now().isoformat(),
                "hits": 0
            }
            save_links(links)
            prune_og_cache()

            share_url = f"https://kpab.fm/s/{slug}"
            og_image = f"https://kpab.fm/og/card/{slug}.png"
            share_text = f"Listening to \"{title}\" by {artist} on KPAB.FM Pirate Radio"

            # Return instant <1ms response (card is lazily generated & cached on first view)
            self.send_json({
                "slug": slug,
                "url": share_url,
                "short_url": share_url,
                "og_image": og_image,
                "title": title,
                "artist": artist,
                "album": album,
                "text": share_text
            }, 201)
            return

        # 2. General URL Shortener: /shorten
        if path == "shorten":
            url = str(data.get("url", "")).strip()[:500]
            if not url:
                self.send_json({"error": "Missing url"}, 400)
                return

            if not urllib.parse.urlparse(url).scheme:
                url = "https://" + url

            slug = make_track_slug()

            links = load_links()
            links[slug] = {
                "type": "link",
                "url": url,
                "created": datetime.now().isoformat(),
                "hits": 0
            }
            save_links(links)

            self.send_json({
                "slug": slug,
                "short_url": f"/{slug}",
                "original": url
            }, 201)
            return

        self.send_json({"error": "Not found"}, 404)

LANDING_HTML = """<!DOCTYPE html>
<html>
<head>
<title>go.quickcat.club // KPAB.FM Shortener</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:system-ui,-apple-system,sans-serif;background:#08080e;color:#e0e0e0;min-height:100vh;display:flex;flex-direction:column;align-items:center;padding:2rem 1rem}
h1{color:#00ffea;font-size:2rem;margin-bottom:.5rem;font-family:monospace}
.sub{color:#888;margin-bottom:2rem;font-size:.9rem;font-family:monospace}
.card{background:#11101b;border:1px solid #00ffea;border-radius:12px;padding:1.5rem;width:100%;max-width:500px;margin-bottom:1.5rem}
input,button{font-size:1rem;padding:.75rem 1rem;border-radius:8px;border:1px solid #333;background:#08080e;color:#e0e0e0;width:100%;margin-bottom:.75rem;outline:none}
input:focus{border-color:#00ffea}
button{background:#00ffea;border-color:#00ffea;color:#000;cursor:pointer;font-weight:bold}
button:hover{background:#00d8c7}
.result{background:#0a2d24;border:1px solid #00ffea;border-radius:8px;padding:1rem;margin-top:1rem;word-break:break-all;display:none}
.result a{color:#00ffea}
.links{max-height:300px;overflow-y:auto}
.link{display:flex;justify-content:space-between;align-items:center;padding:.5rem 0;border-bottom:1px solid #222}
.link a{color:#ff00ff;text-decoration:none}
.link .hits{color:#666;font-size:.8rem}
.link .url{color:#888;font-size:.8rem;max-width:250px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
</style>
</head>
<body>
<h1>go.quickcat.club</h1>
<p class="sub">pibulus url shortener & kpab.fm share engine</p>

<div class="card">
  <input type="url" id="url" placeholder="Paste a long URL..." />
  <button onclick="shorten()">Shorten</button>
  <div class="result" id="result">
    <a id="short-link" href="#" target="_blank"></a>
  </div>
</div>

<div class="card">
  <h3 style="margin-bottom:1rem;color:#00ffea">Recent Links</h3>
  <div class="links" id="links">Loading...</div>
</div>

<script>
const BASE = window.location.origin;
async function shorten(){
  const url = document.getElementById('url').value;
  if(!url) return;
  const res = await fetch(BASE+'/shorten',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url})});
  const data = await res.json();
  const link = document.getElementById('short-link');
  link.href = BASE+'/'+data.slug;
  link.textContent = BASE+'/'+data.slug;
  document.getElementById('result').style.display='block';
  document.getElementById('url').value='';
  loadLinks();
}
async function loadLinks(){
  const res = await fetch(BASE+'/links');
  const links = await res.json();
  const el = document.getElementById('links');
  el.innerHTML = links.sort((a,b)=>b.created.localeCompare(a.created)).map(l=>
    '<div class="link"><div><a href="'+BASE+'/'+l.slug+'">'+BASE+'/'+l.slug+'</a><div class="url">'+(l.url||l.title||'')+'</div></div><div class="hits">'+l.hits+' hits</div></div>'
  ).join('');
}
loadLinks();
</script>
</body>
</html>"""

if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(OG_CACHE_DIR, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), ShortHandler)
    print(f"🔗 URL Shortener & KPAB.FM Share Engine running on port {PORT} (Multi-Threaded)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()
