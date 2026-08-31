"""
pibulus URL shortener & KPAB.FM OpenGraph card generator
Runs on: port 8088

Endpoints:
  POST /api/share      → Create a KPAB.FM track share link & card
  GET  /api/share/info → Get track metadata for a slug (?s=<slug>)
  GET  /s/:slug        → Dynamic crawler OpenGraph HTML or 302 redirect for humans
  GET  /og/card/:slug.png → Dynamic 1200x630 high-res OpenGraph card image (Pillow, cached)
  GET  /og/card.png    → Direct dynamic card generation (?t=...&a=...&art=...)
  
  -- Legacy / General Shortener --
  POST /shorten        → {"url": "https://...", "slug": "optional"}
  GET  /:slug          → 302 redirect to original URL
  GET  /links          → JSON list of all shortened URLs
  GET  /stats          → Basic stats
"""

import json
import hashlib
import os
import io
import re
import sys
import random
import urllib.parse
import urllib.request
from http.server import HTTPServer, BaseHTTPRequestHandler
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

# Colors
BG_RGB = (8, 8, 14)
CYAN = (0, 255, 234)
MAGENTA = (255, 0, 255)
AMBER = (255, 176, 0)
WHITE = (255, 254, 247)
MUTED = (160, 160, 185)
DIM = (110, 110, 135)

def blend_color(fg, bg, alpha):
    return tuple(int(fg[i] * alpha + bg[i] * (1.0 - alpha)) for i in range(3))

def load_links():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_links(links):
    os.makedirs(DATA_DIR, exist_ok=True)
    temp_file = DATA_FILE + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(links, f, indent=2, ensure_ascii=False)
    os.replace(temp_file, DATA_FILE)

def make_track_slug(artist, title):
    seed = f"{artist}:{title}"
    h = hashlib.sha256(seed.encode()).hexdigest()[:6]
    return h

def generate_og_card(title, artist, album="", genre="", art_url="", output_path=None):
    W, H = 1200, 630
    img = Image.new("RGBA", (W, H), BG_RGB + (255,))
    
    # Fonts
    font_mono_bold = ImageFont.truetype("/home/pibulus/.local/share/fonts/ShareTechMono-Regular.ttf", 20)
    font_mono_title = ImageFont.truetype("/home/pibulus/.local/share/fonts/ShareTechMono-Regular.ttf", 34)
    font_sans_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 42)
    font_mono_sub = ImageFont.truetype("/home/pibulus/.local/share/fonts/ShareTechMono-Regular.ttf", 22)
    font_mono_small = ImageFont.truetype("/home/pibulus/.local/share/fonts/ShareTechMono-Regular.ttf", 15)
    font_vt = ImageFont.truetype("/home/pibulus/.local/share/fonts/VT323-Regular.ttf", 28)

    # Ambient glows
    glow_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow_layer)
    glow_draw.ellipse((-100, -100, 380, 380), fill=(0, 255, 234, 45))
    glow_draw.ellipse((880, 320, 1380, 820), fill=(255, 0, 255, 45))
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(90))
    img = Image.alpha_composite(img, glow_layer)

    # Background scanlines & dots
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

    # Album Art
    art_x, art_y, art_size = 50, 105, 380
    art_img = None
    if art_url:
        fetch_url = art_url
        if "kpab.fm/" in art_url:
            fetch_url = art_url.replace("https://kpab.fm/", "http://172.17.0.1:8500/")
        try:
            req = urllib.request.Request(fetch_url, headers={"User-Agent": "Mozilla/5.0 (PibulusOG/1.0)"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                raw_data = resp.read()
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

    draw.rounded_rectangle((rx, ry, rx+160, ry+32), radius=6, fill=magenta_tint_bg, outline=MAGENTA, width=1)
    draw.text((rx+80, ry+16), "NOW PLAYING", font=font_mono_small, fill=(255, 120, 255), anchor="mm")

    genre_str = (genre or "PIRATE RADIO").upper()
    genre_w = len(genre_str) * 10 + 24
    draw.rounded_rectangle((rx+175, ry, rx+175+genre_w, ry+32), radius=6, fill=cyan_tint_bg, outline=CYAN, width=1)
    draw.text((rx+175 + genre_w//2, ry+16), genre_str, font=font_mono_small, fill=CYAN, anchor="mm")

    title_text = title or "Unknown Track"
    if len(title_text) > 28:
        words = title_text.split()
        l1, l2 = "", ""
        for w in words:
            if len(l1 + " " + w) <= 24 and not l2:
                l1 = (l1 + " " + w).strip()
            else:
                l2 = (l2 + " " + w).strip()
        draw.text((rx, ry+65), l1, font=font_sans_title, fill=WHITE)
        if l2:
            draw.text((rx, ry+115), l2[:26] + ("..." if len(l2)>26 else ""), font=font_sans_title, fill=WHITE)
            artist_y = ry + 175
        else:
            artist_y = ry + 130
    else:
        draw.text((rx, ry+68), title_text, font=font_sans_title, fill=WHITE)
        artist_y = ry + 130

    draw.text((rx, artist_y), (artist or "KPAB.FM").upper(), font=font_mono_title, fill=CYAN)

    if album:
        draw.text((rx, artist_y+42), f"ALBUM: {album[:38]}", font=font_mono_sub, fill=MUTED)

    # Equalizer Waveform Bars
    random.seed(abs(hash(title + artist)) % 10000)
    for i in range(24):
        bh = random.randint(15, 68)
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
    title = data.get("title", "KPAB.FM")
    artist = data.get("artist", "Pirate Radio")
    album = data.get("album", "")
    genre = data.get("genre", "Pirate Radio")
    
    full_title = f"{title} — {artist} | KPAB.FM Pirate Radio"
    description = f"Broadcast live from Brunswick on KPAB.FM pirate radio. 13,000+ hand-curated tracks. No algorithms, no ads, just pure audio drift."
    card_url = f"https://kpab.fm/og/card/{slug}.png"
    target_url = f"https://kpab.fm/?s={slug}"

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
  <meta property="og:url" content="https://kpab.fm/s/{slug}">
  <meta property="og:site_name" content="KPAB.FM — Pirate Radio">
  <meta property="og:title" content="▶ {title} — {artist}">
  <meta property="og:description" content="{description}">
  <meta property="og:image" content="{card_url}">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="630">
  <meta property="og:image:type" content="image/png">
  <meta property="og:audio" content="https://kpab.fm/radio.mp3">
  <meta property="music:song" content="{title}">
  <meta property="music:musician" content="{artist}">
  
  <!-- Twitter Cards -->
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:url" content="https://kpab.fm/s/{slug}">
  <meta name="twitter:title" content="▶ {title} — {artist} | KPAB.FM">
  <meta name="twitter:description" content="{description}">
  <meta name="twitter:image" content="{card_url}">
  
  <!-- Fallback Redirect for standard browser navigation -->
  <meta http-equiv="refresh" content="0; url={target_url}">
  <script>window.location.replace({json.dumps(target_url)});</script>
  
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
    <div style="color: #fffef7; font-size: 16px; margin-bottom: 4px;">{title}</div>
    <div style="color: #00ffea; font-size: 14px;">{artist}</div>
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

    def send_image(self, img, code=200, cache_secs=604800):
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        body = buf.getvalue()
        self.send_response(code)
        self.send_header("Content-Type", "image/png")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", f"public, max-age={cache_secs}")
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
            self.send_image(img, cache_secs=15 if is_live_query else 604800)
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

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body) if body else {}
        except json.JSONDecodeError:
            self.send_json({"error": "Invalid JSON"}, 400)
            return

        # 1. KPAB.FM Share Creation: /api/share or /s/create
        if path in ("api/share", "s/create", "api/share/create"):
            title = data.get("title", "").strip() or "KPAB.FM"
            artist = data.get("artist", "").strip() or "Pirate Radio"
            album = data.get("album", "").strip()
            genre = data.get("genre", "").strip()
            art = data.get("art", "").strip()
            
            slug = data.get("slug", "").strip()
            if not slug:
                slug = make_track_slug(artist, title)

            slug = re.sub(r'[^a-zA-Z0-9_-]', '', slug)[:24]
            if not slug:
                slug = hashlib.sha256(str(random.random()).encode()).hexdigest()[:6]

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
                "hits": links.get(slug, {}).get("hits", 0)
            }
            save_links(links)

            os.makedirs(OG_CACHE_DIR, exist_ok=True)
            card_path = os.path.join(OG_CACHE_DIR, f"{slug}.png")
            try:
                generate_og_card(title, artist, album, genre, art, output_path=card_path)
            except Exception:
                pass

            share_url = f"https://kpab.fm/s/{slug}"
            og_image = f"https://kpab.fm/og/card/{slug}.png"
            share_text = f"Listening to \"{title}\" by {artist} on KPAB.FM Pirate Radio"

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
            url = data.get("url", "").strip()
            if not url:
                self.send_json({"error": "Missing url"}, 400)
                return

            if not urllib.parse.urlparse(url).scheme:
                url = "https://" + url

            slug = data.get("slug", "").strip()
            if not slug:
                slug = hashlib.sha256(url.encode()).hexdigest()[:6]

            slug = re.sub(r'[^a-zA-Z0-9_-]', '', slug.lower().replace(" ", "-"))[:32]

            links = load_links()
            links[slug] = {
                "type": "link",
                "url": url,
                "created": datetime.now().isoformat(),
                "hits": links.get(slug, {}).get("hits", 0)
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
  <input type="text" id="slug" placeholder="Custom slug (optional)" />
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
  const slug = document.getElementById('slug').value;
  if(!url) return;
  const res = await fetch(BASE+'/shorten',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url,slug})});
  const data = await res.json();
  const link = document.getElementById('short-link');
  link.href = BASE+'/'+data.slug;
  link.textContent = BASE+'/'+data.slug;
  document.getElementById('result').style.display='block';
  document.getElementById('url').value='';
  document.getElementById('slug').value='';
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
    server = HTTPServer(("0.0.0.0", PORT), ShortHandler)
    print(f"🔗 URL Shortener & KPAB.FM Share Engine running on port {PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.server_close()
