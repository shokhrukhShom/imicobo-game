#!/usr/bin/env python3
"""
iMicobo relay + karaoke backend (zero third-party dependencies).

Two jobs in one tiny server, so a $5 box runs the whole thing:

1) MIC PAIRING — multi-mic. A screen opens a ROOM (one code). Up to 6 phones
   join the same code; each gets its own mic id and does its own WebRTC
   handshake with the screen. The screen mixes every mic into one output.
   The audio never touches this server — only the little handshake blobs do.

2) KARAOKE LOOKUP — turn a song title into a playable YouTube video, resolved
   ONCE via the free YouTube Data API and cached on disk so every future
   visitor is served for free. That cache is what keeps us inside the free
   daily quota.

Run from this folder:
    YT_API_KEY=your_free_key  python3 relay.py

No key? The server still runs — /search and /resolve just report `nokey`,
and the frontend falls back to opening YouTube directly. Nothing breaks.
"""
import json, os, random, socket, threading, time, urllib.parse, urllib.request
import sqlite3, hmac, hashlib, base64, re, smtplib, ssl
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

# ---- load .env (stdlib, no dependency). The real environment / a systemd
#      EnvironmentFile ALWAYS wins; .env only fills in what isn't already set,
#      so you can keep secrets in .env for local runs and export them in prod.
#      Lines starting with # are ignored, so a commented LIVE key stays off. ----
def _load_dotenv():
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.environ.get("DOTENV"), os.path.join(here, ".env"), ".env"):
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    if line.startswith("export "):
                        line = line[7:].lstrip()
                    key, _, val = line.partition("=")
                    key, val = key.strip(), val.strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                        val = val[1:-1]
                    if key and key not in os.environ:
                        os.environ[key] = val
        except Exception:
            pass
        break  # first existing .env wins
_load_dotenv()

PORT = int(os.environ.get("PORT", "8080"))

# Your free YouTube Data API v3 key. Kept SERVER-SIDE on purpose so it is never
# exposed in the browser. See README for the 5-minute, no-cost setup.
YT_API_KEY = os.environ.get("YT_API_KEY", "").strip()

# ---- mic pairing config ----
CODE_DIGITS = 6                # 6 = 1,000,000 combos (safe on the public relay)
SESSION_TTL = 15 * 60          # abandoned rooms expire
MAX_MICS = 6                   # how many phones can share one screen

# Brute-force guard: cap how many /join attempts one IP can make per minute.
# Even a short code is unbreakable when guesses are throttled this hard.
JOIN_LIMIT_PER_MIN = 30
join_hits = {}                 # ip -> [recent attempt timestamps]
join_lock = threading.Lock()

# ---- karaoke cache ----
CACHE_FILE = os.environ.get("CACHE_FILE", "yt_cache.json")
CACHE_TTL  = 30 * 24 * 3600    # re-verify a cached video after ~30 days

# A room is: {"created": ts, "mics": { mic_id: {name, offer, answer, created} }}
sessions = {}
cache = {}                     # "resolve:<q>" / "search:<q>" -> {"v": data, "t": ts}
lock = threading.Lock()
cache_lock = threading.Lock()

def _session_janitor():
    """Continuously drop abandoned rooms + stale unanswered mics, so the relay
    self-cleans no matter how many devices connect or how long they run. An active
    screen heartbeats its room on every poll, so only truly idle rooms expire."""
    while True:
        try:
            now = time.time()
            with lock:
                for c in [c for c, s in sessions.items() if now - s.get("created", 0) > SESSION_TTL]:
                    sessions.pop(c, None)
                for s in sessions.values():
                    mics = s.get("mics", {})
                    for mid in [mid for mid, m in mics.items()
                                if not m.get("answer") and now - m.get("created", 0) > 120]:
                        mics.pop(mid, None)
        except Exception:
            pass
        try:
            global _last_prune
            if now - _last_prune > 3600:        # hourly: trim old analytics rows
                prune_analytics(); _last_prune = now
        except Exception:
            pass
        time.sleep(30)
_last_prune = 0


# ---------------------------------------------------------------- cache helpers
def load_cache():
    global cache
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            cache = json.load(f)
    except Exception:
        cache = {}


def save_cache():
    try:
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def cache_get(key):
    with cache_lock:
        e = cache.get(key)
        if not e:
            return None
        if time.time() - e.get("t", 0) > CACHE_TTL:
            cache.pop(key, None)
            return None
        return e.get("v")


def cache_put(key, value):
    with cache_lock:
        cache[key] = {"v": value, "t": time.time()}
    save_cache()


# ---------------------------------------------------------------- youtube calls
def yt_search(query, limit=8):
    """Return a list of {id,title,channel,thumb} for a karaoke search."""
    q = query if "karaoke" in query.lower() else query + " karaoke"
    params = urllib.parse.urlencode({
        "part": "snippet", "type": "video", "videoEmbeddable": "true",
        "maxResults": str(limit), "q": q, "key": YT_API_KEY,
    })
    url = "https://www.googleapis.com/youtube/v3/search?" + params
    req = urllib.request.Request(url, headers={"User-Agent": "imicobo/1.0"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    out = []
    for it in data.get("items", []):
        vid = (it.get("id") or {}).get("videoId")
        sn = it.get("snippet") or {}
        if not vid:
            continue
        thumbs = sn.get("thumbnails") or {}
        thumb = ((thumbs.get("medium") or thumbs.get("default") or {}).get("url", ""))
        out.append({"id": vid, "title": sn.get("title", ""),
                    "channel": sn.get("channelTitle", ""), "thumb": thumb})
    return out


def itunes_art(title, artist):
    """Free album artwork from Apple's iTunes Search API — no key, no quota."""
    term = (artist + " " + title).strip()
    params = urllib.parse.urlencode({"term": term, "entity": "song",
                                     "limit": "1", "country": "US"})
    url = "https://itunes.apple.com/search?" + params
    req = urllib.request.Request(url, headers={"User-Agent": "imicobo/1.0"})
    with urllib.request.urlopen(req, timeout=5) as r:
        data = json.load(r)
    items = data.get("results") or []
    if not items:
        return None
    art = items[0].get("artworkUrl100") or items[0].get("artworkUrl60")
    if not art:
        return None
    return art.replace("100x100bb", "400x400bb").replace("60x60bb", "400x400bb")


# ---------------------------------------------------------------- room helpers
def _assign_mic_id(room):
    """Smallest free id 1..MAX_MICS as a string, or None if the room is full."""
    used = set(room["mics"].keys())
    for i in range(1, MAX_MICS + 1):
        if str(i) not in used:
            return str(i)
    return None


def _roster(room):
    """Public view the screen polls: who's here and whether their offer is ready."""
    return [{"id": mid, "name": m.get("name", ""),
             "hasOffer": m.get("offer") is not None}
            for mid, m in sorted(room["mics"].items(), key=lambda kv: int(kv[0]))]



# ============================================================ accounts + paywall
APP_SECRET            = os.environ.get("APP_SECRET", "dev-insecure-change-me").encode()
# The admin dashboard (/admin.html) is unlocked only for THIS signed-in account.
# Set ADMIN_EMAIL in .env to your own iMicobo login email. Empty = no admin access.
ADMIN_EMAIL           = os.environ.get("ADMIN_EMAIL", "").strip().lower()
STRIPE_SECRET_KEY     = os.environ.get("STRIPE_SECRET_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
PRICE_DAY     = os.environ.get("STRIPE_PRICE_DAY",     "price_1Ua1xhEOL6Jd9NbKzE2Ric2A")
PRICE_QUARTER = os.environ.get("STRIPE_PRICE_QUARTER", "price_1Ua1xhEOL6Jd9NbKz5YmPQ99")
# $5/year ad-free price. Picks the LIVE price id when your secret key is a live
# key (sk_live…), otherwise the SANDBOX price id — so flipping to live keys and
# uncommenting STRIPE_AD_FREE_LIVE in .env is all it takes to go live.
# (STRIPE_PRICE_YEAR is still honored as a fallback for older configs.)
_STRIPE_LIVE  = STRIPE_SECRET_KEY.startswith("sk_live")
PRICE_YEAR    = ((os.environ.get("STRIPE_AD_FREE_LIVE", "").strip() if _STRIPE_LIVE
                  else os.environ.get("STRIPE_AD_FREE_SANDBOX", "").strip())
                 or os.environ.get("STRIPE_PRICE_YEAR", "").strip())
# Google Sign-In — Client ID is public (safe in the page); no client secret needed
# for the ID-token flow. Verified server-side against Google's tokeninfo endpoint.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID",
    "218796516810-rjvhmkc177g7elicnh1f6616td6jrekr.apps.googleusercontent.com").strip()
PLAN_SECONDS  = {"day": 24*3600, "quarter": 90*24*3600, "year": 365*24*3600}
FREE_SONGS    = int(os.environ.get("FREE_SONGS", "5"))   # advertised to the frontend
# Free songs are counted on the SERVER (per IP, or per account when signed in) so
# incognito / a new browser can't reset them. Day rolls over at midnight in this
# timezone offset from UTC (hours) — default UTC; set to -7 for US Mountain, etc.
FREE_RESET_OFFSET = int(os.environ.get("FREE_RESET_OFFSET_HOURS", "0")) * 3600
DB_FILE       = os.environ.get("DB_FILE", "imicobo.db")

# Email (SMTP) — for sign-up verification + password reset. Password goes in .env.
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.hostinger.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))   # 587 STARTTLS (465 is often blocked on VPS hosts)
SMTP_USER = os.environ.get("SMTP_USER", "support@imicobo.com")
SMTP_PASS = os.environ.get("SMTP_PASS", "").strip()
SMTP_FROM = os.environ.get("SMTP_FROM", "iMicobo <%s>" % SMTP_USER)

_db = sqlite3.connect(DB_FILE, check_same_thread=False)
_db.execute("""CREATE TABLE IF NOT EXISTS grants(
    checkout_id TEXT PRIMARY KEY, email TEXT NOT NULL, product TEXT,
    expires_at REAL NOT NULL, created_at REAL NOT NULL)""")
_db.execute("""CREATE TABLE IF NOT EXISTS consents(
    email TEXT PRIMARY KEY, opted_in INTEGER, updated_at REAL)""")
_db.execute("""CREATE TABLE IF NOT EXISTS users(
    email TEXT PRIMARY KEY, pwhash TEXT NOT NULL, verified INTEGER DEFAULT 0,
    created_at REAL NOT NULL)""")
_db.execute("""CREATE TABLE IF NOT EXISTS tokens(
    token TEXT PRIMARY KEY, email TEXT NOT NULL, kind TEXT NOT NULL, expires_at REAL NOT NULL)""")
_db.execute("""CREATE TABLE IF NOT EXISTS freeplays(
    ident TEXT NOT NULL, day TEXT NOT NULL, count INTEGER DEFAULT 0, PRIMARY KEY(ident, day))""")
_db.execute("""CREATE TABLE IF NOT EXISTS scores(
    id INTEGER PRIMARY KEY AUTOINCREMENT, song_id TEXT, song_title TEXT,
    name TEXT, score INTEGER, accuracy INTEGER, country TEXT, city TEXT, created_at REAL)""")
_db.execute("CREATE INDEX IF NOT EXISTS idx_scores_song ON scores(song_id, score DESC)")
_db.execute("CREATE INDEX IF NOT EXISTS idx_scores_time ON scores(created_at)")
# ---- analytics: one row per visitor action; no raw IP is ever stored ----
_db.execute("""CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, vid TEXT, type TEXT,
    path TEXT, song TEXT, country TEXT, meta TEXT)""")
_db.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts)")
_db.execute("CREATE INDEX IF NOT EXISTS idx_events_type ON events(type, ts)")
# ---- visitors: one rich row per visitor (live status + geo + device + IP) ----
_db.execute("""CREATE TABLE IF NOT EXISTS visitors(
    vid TEXT PRIMARY KEY, first_seen REAL, last_seen REAL, started REAL,
    ip TEXT, country TEXT, region TEXT, city TEXT, lat REAL, lng REAL,
    ua TEXT, device TEXT, browser TEXT, os TEXT, referrer TEXT,
    activity TEXT, song TEXT, path TEXT,
    visits INTEGER DEFAULT 0, pageviews INTEGER DEFAULT 0, plays INTEGER DEFAULT 0)""")
_db.execute("CREATE INDEX IF NOT EXISTS idx_visitors_seen ON visitors(last_seen)")
_db.commit()
_db_lock = threading.Lock()

# ---- server-side free-song counter (per IP or per account, per day) ----
def free_day():
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + FREE_RESET_OFFSET))
def free_count(ident):
    with _db_lock:
        row = _db.execute("SELECT count FROM freeplays WHERE ident=? AND day=?",
                          (ident, free_day())).fetchone()
    return row[0] if row else 0
def free_remaining(ident):
    return max(0, FREE_SONGS - free_count(ident))
def free_consume(ident):
    """Try to use one free song. Returns (allowed, remaining)."""
    day = free_day()
    with _db_lock:
        row = _db.execute("SELECT count FROM freeplays WHERE ident=? AND day=?", (ident, day)).fetchone()
        c = row[0] if row else 0
        if c >= FREE_SONGS:
            return (False, 0)
        c += 1
        _db.execute("INSERT INTO freeplays(ident,day,count) VALUES(?,?,?) "
                    "ON CONFLICT(ident,day) DO UPDATE SET count=excluded.count", (ident, day, c))
        _db.commit()
    return (True, max(0, FREE_SONGS - c))

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
def valid_email(e):  return bool(e and EMAIL_RE.match(e) and len(e) <= 254)

# ---- password hashing (stdlib PBKDF2; no bcrypt dependency) ----
def hash_pw(pw):
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return "pbkdf2$200000$" + _b64(salt) + "$" + _b64(dk)
def verify_pw(pw, stored):
    try:
        algo, iters, salt_b, dk_b = stored.split("$")
        test = hashlib.pbkdf2_hmac("sha256", pw.encode(), _unb64(salt_b), int(iters))
        return hmac.compare_digest(test, _unb64(dk_b))
    except Exception:
        return False

# ---- user records ----
def get_user(email):
    with _db_lock:
        return _db.execute("SELECT email,pwhash,verified FROM users WHERE email=?",
                           (email.lower(),)).fetchone()
def create_user(email, pw):
    with _db_lock:
        _db.execute("INSERT INTO users(email,pwhash,verified,created_at) VALUES(?,?,0,?)",
                    (email.lower(), hash_pw(pw), time.time()))
        _db.commit()
def set_verified(email):
    with _db_lock:
        _db.execute("UPDATE users SET verified=1 WHERE email=?", (email.lower(),)); _db.commit()
def set_password(email, pw):
    with _db_lock:
        _db.execute("UPDATE users SET pwhash=?, verified=1 WHERE email=?",
                    (hash_pw(pw), email.lower())); _db.commit()
def upsert_password(email, pw):
    """Set a password, creating a verified account if none exists yet.
    Used after Stripe checkout ('claim your account') and by password reset,
    so a paid-but-passwordless email can become a real login."""
    with _db_lock:
        _db.execute("INSERT INTO users(email,pwhash,verified,created_at) VALUES(?,?,1,?) "
                    "ON CONFLICT(email) DO UPDATE SET pwhash=excluded.pwhash, verified=1",
                    (email.lower(), hash_pw(pw), time.time())); _db.commit()
def has_password(email):
    return bool(email and get_user(email))
def has_grant(email):
    if not email: return False
    with _db_lock:
        return _db.execute("SELECT 1 FROM grants WHERE email=? LIMIT 1",
                           (email.lower(),)).fetchone() is not None
def reset_unverified(email, pw):
    """Re-register an account that never confirmed its email: new password, still unverified."""
    with _db_lock:
        _db.execute("UPDATE users SET pwhash=?, verified=0 WHERE email=?",
                    (hash_pw(pw), email.lower())); _db.commit()

# ---- one-time email tokens (verify / reset) ----
def make_token(email, kind, ttl):
    tok = _b64(os.urandom(24))
    with _db_lock:
        _db.execute("DELETE FROM tokens WHERE expires_at < ?", (time.time(),))
        _db.execute("INSERT INTO tokens(token,email,kind,expires_at) VALUES(?,?,?,?)",
                    (tok, email.lower(), kind, time.time() + ttl)); _db.commit()
    return tok
def use_token(tok, kind):
    if not tok: return None
    with _db_lock:
        row = _db.execute("SELECT email,expires_at FROM tokens WHERE token=? AND kind=?",
                          (tok, kind)).fetchone()
        if row:
            _db.execute("DELETE FROM tokens WHERE token=?", (tok,)); _db.commit()
    if not row or row[1] < time.time(): return None
    return row[0]

# ---- send mail over SMTP (SSL). Returns True on success. ----
def send_email(to, subject, text, html=None):
    if not SMTP_PASS:
        print("  [email] SMTP_PASS not set — cannot send to", to); return False
    try:
        msg = EmailMessage()
        msg["From"] = SMTP_FROM; msg["To"] = to; msg["Subject"] = subject
        msg.set_content(text)
        if html: msg.add_alternative(html, subtype="html")
        ctx = ssl.create_default_context()
        if SMTP_PORT == 465:                        # implicit TLS
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=20) as s:
                s.login(SMTP_USER, SMTP_PASS); s.send_message(msg)
        else:                                       # 587 (or other) → STARTTLS
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20) as s:
                s.ehlo(); s.starttls(context=ctx); s.ehlo()
                s.login(SMTP_USER, SMTP_PASS); s.send_message(msg)
        return True
    except Exception as e:
        print("  [email] send failed:", e); return False

def _email_wrap(title, intro, button_label, link):
    text = f"{intro}\n\n{link}\n\nIf you didn't request this, you can ignore this email.\n— iMicobo"
    html = (f"<div style='font-family:sans-serif;max-width:460px;margin:auto'>"
            f"<h2 style='color:#0a0c10'>{title}</h2><p>{intro}</p>"
            f"<p><a href='{link}' style='display:inline-block;background:#5eead4;color:#06231f;"
            f"text-decoration:none;font-weight:700;padding:12px 22px;border-radius:10px'>{button_label}</a></p>"
            f"<p style='color:#8593a5;font-size:13px'>Or paste this link:<br>{link}</p>"
            f"<p style='color:#8593a5;font-size:12px'>If you didn't request this, ignore this email.</p></div>")
    return text, html

def send_verify_email(email, base_url):
    tok = make_token(email, "verify", 48*3600)
    link = base_url + "/verify?token=" + urllib.parse.quote(tok)
    t, h = _email_wrap("Confirm your email",
        "Welcome to iMicobo! Confirm your email to finish setting up your account:",
        "Confirm email", link)
    return send_email(email, "Confirm your iMicobo email", t, h)

def send_reset_email(email, base_url):
    tok = make_token(email, "reset", 2*3600)
    link = base_url + "/reset?token=" + urllib.parse.quote(tok)
    t, h = _email_wrap("Set your password",
        "Use this link to set (or reset) the password for your iMicobo account. It works for 2 hours:",
        "Set password", link)
    return send_email(email, "Set your iMicobo password", t, h)

def grant_access(email, product, checkout_id, seconds):
    now = time.time()
    with _db_lock:
        _db.execute("INSERT OR IGNORE INTO grants(checkout_id,email,product,expires_at,created_at)"
                    " VALUES(?,?,?,?,?)", (checkout_id, email.lower(), product, now+seconds, now))
        _db.commit()

def entitlement(email):
    """Returns (active, expires_at, product) for the account's best grant."""
    if not email: return (False, 0, None)
    with _db_lock:
        row = _db.execute("SELECT product, expires_at FROM grants WHERE email=? "
                          "ORDER BY expires_at DESC LIMIT 1", (email.lower(),)).fetchone()
    if not row or not row[1]:
        return (False, 0, None)
    return (row[1] > time.time(), row[1], row[0])

def set_consent(email, opted_in):
    with _db_lock:
        _db.execute("INSERT INTO consents(email,opted_in,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(email) DO UPDATE SET opted_in=excluded.opted_in, updated_at=excluded.updated_at",
                    (email.lower(), 1 if opted_in else 0, time.time()))
        _db.commit()

# ---- leaderboard / scores ------------------------------------------------
import re as _re, datetime as _dt
_MAX_SCORE = 2_000_000
_BANNED = {"fuck","shit","bitch","cunt","nigger","nigga","faggot","retard","rape",
    "slut","whore","dick","pussy","asshole","bastard","penis","vagina","porn",
    "nazi","hitler","kkk","molest","pedo"}   # names containing any of these are rejected
_score_hits = {}

def clean_name(raw):
    s = _re.sub(r"\s+", " ", (raw or "").strip())
    s = "".join(ch for ch in s if ch.isprintable())[:20]
    if not s: return None, "Please enter a name."
    compact = _re.sub(r"[^a-z]", "", s.lower())
    for w in _BANNED:
        if w in compact: return None, "Please choose a different name."
    return s, None

def score_rate_ok(ip):
    now = time.time(); arr = [t for t in _score_hits.get(ip, []) if now - t < 3600]
    if len(arr) >= 30: _score_hits[ip] = arr; return False
    arr.append(now); _score_hits[ip] = arr; return True

def _period_start(scope):
    n = _dt.datetime.now(_dt.timezone.utc)
    utc = _dt.timezone.utc
    if scope == "day":   return _dt.datetime(n.year, n.month, n.day, tzinfo=utc).timestamp()
    if scope == "month": return _dt.datetime(n.year, n.month, 1, tzinfo=utc).timestamp()
    if scope == "year":  return _dt.datetime(n.year, 1, 1, tzinfo=utc).timestamp()
    return 0

def record_score(song_id, song_title, name, score, accuracy, country, city):
    with _db_lock:
        _db.execute("INSERT INTO scores(song_id,song_title,name,score,accuracy,country,city,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (song_id, song_title, name, score, accuracy, country, city, time.time()))
        _db.commit()

def song_ranks(song_id, score, country, city):
    """1-based placement of `score` on this song, worldwide / in-country / in-city."""
    def rank(where, args):
        gt = _db.execute("SELECT count(*) FROM scores WHERE "+where+" AND score>?", args+(score,)).fetchone()[0]
        tot= _db.execute("SELECT count(*) FROM scores WHERE "+where, args).fetchone()[0]
        return gt+1, tot
    out = {}
    with _db_lock:
        out["world"], out["world_total"] = rank("song_id=?", (song_id,))
        if country:
            out["country"], out["country_total"] = rank("song_id=? AND country=?", (song_id, country))
        if country and city:
            out["city"], out["city_total"] = rank("song_id=? AND country=? AND city=?", (song_id, country, city))
    return out

def leaderboard(scope, song_id=None, limit=10):
    limit = max(1, min(50, int(limit or 10)))
    cols = "name,score,accuracy,country,city,song_title,created_at"
    with _db_lock:
        if scope == "song" and song_id:
            rows = _db.execute("SELECT "+cols+" FROM scores WHERE song_id=? "
                               "ORDER BY score DESC, created_at ASC LIMIT ?", (song_id, limit)).fetchall()
        elif scope == "country":
            st = _period_start("year")
            rows = _db.execute("SELECT "+cols+" FROM scores s WHERE created_at>=? AND country<>'' "
                               "AND score=(SELECT MAX(score) FROM scores WHERE country=s.country AND created_at>=?) "
                               "GROUP BY country ORDER BY score DESC LIMIT ?", (st, st, limit)).fetchall()
        else:
            st = _period_start(scope if scope in ("month","year") else "month")
            rows = _db.execute("SELECT "+cols+" FROM scores WHERE created_at>=? "
                               "ORDER BY score DESC, created_at ASC LIMIT ?", (st, limit)).fetchall()
    return [{"name":r[0],"score":r[1],"accuracy":r[2],"country":r[3],"city":r[4],
             "song_title":r[5],"created_at":r[6]} for r in rows]

# ============================ ANALYTICS / ADMIN ============================
LIVE_WINDOW   = 90          # a visitor seen within this many seconds counts as "live now"
SESSION_GAP   = 1800        # >30 min of silence starts a new visit (for session-length stats)
_track_hits   = {}
def track_rate_ok(ip):      # cheap flood guard (beacons are small + frequent)
    now = time.time(); arr = [t for t in _track_hits.get(ip, []) if now - t < 300]
    if len(arr) >= 400: _track_hits[ip] = arr; return False
    arr.append(now); _track_hits[ip] = arr; return True

def is_admin(email):
    return bool(ADMIN_EMAIL and email and email.lower() == ADMIN_EMAIL)

def parse_ua(ua):
    """Tiny, dependency-free user-agent classifier → (device, browser, os)."""
    u = (ua or "").lower()
    if "ipad" in u or ("android" in u and "mobile" not in u) or "tablet" in u: device = "Tablet"
    elif "mobile" in u or "iphone" in u or "android" in u or "ipod" in u:      device = "Mobile"
    else:                                                                       device = "Desktop"
    if   "edg/" in u or "edga" in u or "edgios" in u: browser = "Edge"
    elif "opr/" in u or "opera" in u:                 browser = "Opera"
    elif "samsungbrowser" in u:                       browser = "Samsung"
    elif "crios" in u:                                browser = "Chrome"
    elif "fxios" in u or "firefox" in u:              browser = "Firefox"
    elif "chrome" in u and "chromium" not in u:       browser = "Chrome"
    elif "safari" in u and "chrome" not in u:         browser = "Safari"
    elif "bot" in u or "spider" in u or "crawl" in u: browser = "Bot"
    else:                                             browser = "Other"
    if   "windows" in u:                        os_ = "Windows"
    elif "iphone" in u or "ipad" in u or "ipod" in u or " os " in u and "like mac" in u: os_ = "iOS"
    elif "mac os" in u or "macintosh" in u:     os_ = "macOS"
    elif "android" in u:                        os_ = "Android"
    elif "cros" in u:                           os_ = "ChromeOS"
    elif "linux" in u:                          os_ = "Linux"
    else:                                       os_ = "Other"
    return device, browser, os_

def _host(ref):
    try:
        h = urllib.parse.urlparse(ref).netloc.lower()
        return h[4:] if h.startswith("www.") else h
    except Exception:
        return ""

def track_event(vid, typ, path, song, country, ip="", ua="", referrer="", city="", region="", lat=None, lng=None):
    if not vid: return
    now = time.time()
    device, browser, os_ = parse_ua(ua)
    ref_host = _host(referrer)
    with _db_lock:
        _db.execute("INSERT INTO events(ts,vid,type,path,song,country,meta) VALUES(?,?,?,?,?,?,?)",
                    (now, vid, typ, path, song, country, ref_host))
        row = _db.execute("""SELECT first_seen,last_seen,started,visits,pageviews,plays,
                                    activity,song,referrer,country,region,city,lat,lng
                             FROM visitors WHERE vid=?""", (vid,)).fetchone()
        if row:
            first_seen = row[0] or now
            prev_seen  = row[1] or 0
            new_visit  = (now - prev_seen) > SESSION_GAP
            started    = now if new_visit else (row[2] or now)
            visits     = (row[3] or 0) + (1 if new_visit else 0)
            pageviews  = (row[4] or 0)
            plays      = (row[5] or 0)
            activity   = row[6] or "browsing"
            cur_song   = row[7] or ""
            referrer_h = row[8] or ref_host          # first-touch referrer wins
            country    = country or row[9] or ""
            region     = region  or row[10] or ""
            city       = city    or row[11] or ""
            lat        = lat if lat is not None else row[12]
            lng        = lng if lng is not None else row[13]
        else:
            first_seen, started, visits, pageviews, plays = now, now, 1, 0, 0
            activity, cur_song, referrer_h = "browsing", "", ref_host
        if   typ == "pageview":   pageviews += 1; activity = activity if activity == "singing" else "browsing"
        if   typ == "song_start": activity, cur_song, plays = "singing", song, plays + 1
        elif typ == "song_end":   activity, cur_song = "browsing", ""
        _db.execute("""INSERT INTO visitors(vid,first_seen,last_seen,started,ip,country,region,city,lat,lng,
                         ua,device,browser,os,referrer,activity,song,path,visits,pageviews,plays)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(vid) DO UPDATE SET
                         last_seen=excluded.last_seen, started=excluded.started, ip=excluded.ip,
                         country=excluded.country, region=excluded.region, city=excluded.city,
                         lat=excluded.lat, lng=excluded.lng, ua=excluded.ua, device=excluded.device,
                         browser=excluded.browser, os=excluded.os, referrer=excluded.referrer,
                         activity=excluded.activity, song=excluded.song, path=excluded.path,
                         visits=excluded.visits, pageviews=excluded.pageviews, plays=excluded.plays""",
                    (vid, first_seen, now, started, ip or "", country, region, city, lat, lng,
                     (ua or "")[:300], device, browser, os_, referrer_h, activity, cur_song, path,
                     visits, pageviews, plays))
        _db.commit()

def _avg_session_secs(since):
    """Rough average visit length from event timestamps, split on >30-min gaps."""
    rows = _db.execute("SELECT vid,ts FROM events WHERE ts>=? ORDER BY vid,ts", (since,)).fetchall()
    sessions, cur_vid, s_start, s_last = [], None, None, None
    for vid, ts in rows:
        if vid != cur_vid:
            if cur_vid is not None: sessions.append(s_last - s_start)
            cur_vid, s_start, s_last = vid, ts, ts
        elif ts - s_last > SESSION_GAP:
            sessions.append(s_last - s_start); s_start = ts; s_last = ts
        else:
            s_last = ts
    if cur_vid is not None: sessions.append(s_last - s_start)
    return (sum(sessions) / len(sessions)) if sessions else 0

def admin_stats(start=None, end=None, tz=0):
    """Range-aware dashboard data. start/end are unix seconds (the admin page sends
    local-day boundaries); tz is the admin's UTC offset in minutes so day/hour
    buckets line up with their clock. 'live' is always real-time, not range-bound."""
    now = time.time()
    end   = now if (end is None or end > now + 86400) else float(end)
    start = (now - 30*86400) if (start is None or start < 0) else float(start)
    if start > end: start, end = end, start
    span = max(60.0, end - start)
    tzs  = int(tz) * 60                        # seconds: UTC ts - tzs = local ts
    today = ((int(now - tzs) // 86400) * 86400) + tzs   # UTC ts of the admin's local midnight
    with _db_lock:
        # ---------- live now (real-time, independent of the chosen range) ----------
        live = _db.execute(
            """SELECT vid,country,region,city,activity,song,path,device,browser,started
               FROM visitors WHERE last_seen>? ORDER BY last_seen DESC""", (now - LIVE_WINDOW,)).fetchall()
        live_users = [{"vid": r[0], "country": r[1] or "", "region": r[2] or "", "city": r[3] or "",
                       "activity": r[4] or "browsing", "song": r[5] or "", "path": r[6] or "",
                       "device": r[7] or "", "browser": r[8] or "", "secs": int(now - (r[9] or now))}
                      for r in live]
        # ---------- counters ----------
        def pv(a, b): return _db.execute("SELECT COUNT(*) FROM events WHERE type='pageview' AND ts>=? AND ts<?", (a, b)).fetchone()[0]
        def uv(a, b): return _db.execute("SELECT COUNT(DISTINCT vid) FROM events WHERE ts>=? AND ts<?", (a, b)).fetchone()[0]
        def mic(a, b, mode): return _db.execute("SELECT COUNT(*) FROM events WHERE type='mic_connect' AND song=? AND ts>=? AND ts<?", (mode, a, b)).fetchone()[0]
        rng_views    = pv(start, end)
        rng_visitors = uv(start, end)
        rng_plays    = _db.execute("SELECT COUNT(*) FROM events WHERE type='song_start' AND ts>=? AND ts<?", (start, end)).fetchone()[0]
        new_in_range = _db.execute("SELECT COUNT(*) FROM visitors WHERE first_seen>=? AND first_seen<?", (start, end)).fetchone()[0]
        uvr = rng_visitors or 1
        totals = {
            "live": len(live_users),
            "range_views": rng_views, "range_visitors": rng_visitors, "range_plays": rng_plays,
            "range_new": new_in_range, "range_returning": max(0, rng_visitors - new_in_range),
            "views_per_visit": round(rng_views / uvr, 1),
            "mic_game": mic(start, end, "game"), "mic_youtube": mic(start, end, "youtube"),
            "yt_plays": _db.execute("SELECT COUNT(*) FROM events WHERE type='yt_play' AND ts>=? AND ts<?", (start, end)).fetchone()[0],
            "today_views": pv(today, now + 1), "today_visitors": uv(today, now + 1),
            "all_views":    _db.execute("SELECT COUNT(*) FROM events WHERE type='pageview'").fetchone()[0],
            "all_visitors": _db.execute("SELECT COUNT(*) FROM visitors").fetchone()[0],
            "all_plays":    _db.execute("SELECT COUNT(*) FROM events WHERE type='song_start'").fetchone()[0],
            "total_sessions": _db.execute("SELECT COALESCE(SUM(visits),0) FROM visitors").fetchone()[0],
            "avg_session_secs": int(_avg_session_secs(start)),
        }
        # ---------- time series, bucketed in the admin's local time ----------
        drows = _db.execute(
            "SELECT CAST((ts-?)/86400 AS INT) d, COUNT(*) pv, COUNT(DISTINCT vid) uv "
            "FROM events WHERE type='pageview' AND ts>=? AND ts<? GROUP BY d ORDER BY d", (tzs, start, end)).fetchall()
        daily = [{"date": _dt.datetime.utcfromtimestamp(d*86400).strftime("%Y-%m-%d"),
                  "views": p, "visitors": u} for d, p, u in drows]
        hourly = []
        if span <= 3*86400 + 60:
            hrows = _db.execute(
                "SELECT CAST((ts-?)/3600 AS INT) h, COUNT(*) c FROM events WHERE type='pageview' AND ts>=? AND ts<? "
                "GROUP BY h ORDER BY h", (tzs, start, end)).fetchall()
            hourly = [{"hour": _dt.datetime.utcfromtimestamp(h*3600).strftime("%a %H:00"), "views": c} for h, c in hrows]
        # ---------- breakdowns over the range (from events) ----------
        def egrp(col):
            return _db.execute(f"SELECT {col} k, COUNT(DISTINCT vid) c FROM events "
                               f"WHERE ts>=? AND ts<? AND {col}<>'' GROUP BY k ORDER BY c DESC LIMIT 25",
                               (start, end)).fetchall()
        countries = [{"country": k, "visitors": c} for k, c in egrp("country")]
        referrers = [{"source": k, "visitors": c} for k, c in egrp("meta")]
        top_pages = [{"path": k, "views": c} for k, c in _db.execute(
            "SELECT path k, COUNT(*) c FROM events WHERE type='pageview' AND ts>=? AND ts<? AND path<>'' "
            "GROUP BY k ORDER BY c DESC LIMIT 20", (start, end)).fetchall()]
        songrows = _db.execute(
            "SELECT song, COUNT(*) c, COUNT(DISTINCT vid) u FROM events "
            "WHERE type='song_start' AND song<>'' AND ts>=? AND ts<? GROUP BY song ORDER BY c DESC LIMIT 25",
            (start, end)).fetchall()
        top_songs = [{"song": s, "plays": c, "singers": u} for s, c, u in songrows]
        ytrows = _db.execute(
            "SELECT song, COUNT(*) c, COUNT(DISTINCT vid) u FROM events "
            "WHERE type='yt_play' AND song<>'' AND ts>=? AND ts<? GROUP BY song ORDER BY c DESC LIMIT 25",
            (start, end)).fetchall()
        top_yt = [{"song": s, "plays": c, "singers": u} for s, c, u in ytrows]
        # ---------- device / city / map over the range (visitors active in range) ----------
        sub = "vid IN (SELECT DISTINCT vid FROM events WHERE ts>=? AND ts<?)"
        def vgrp(col):
            return _db.execute(f"SELECT {col} k, COUNT(*) c FROM visitors WHERE {col}<>'' AND {sub} "
                               f"GROUP BY k ORDER BY c DESC LIMIT 20", (start, end)).fetchall()
        devices  = [{"name": k, "count": c} for k, c in vgrp("device")]
        browsers = [{"name": k, "count": c} for k, c in vgrp("browser")]
        oses     = [{"name": k, "count": c} for k, c in vgrp("os")]
        cityrows = _db.execute(f"SELECT city, country, COUNT(*) c FROM visitors WHERE city<>'' AND {sub} "
                               f"GROUP BY city,country ORDER BY c DESC LIMIT 30", (start, end)).fetchall()
        cities = [{"city": ci, "country": co, "visitors": c} for ci, co, c in cityrows]
        maprows = _db.execute(
            f"SELECT vid,lat,lng,city,country,activity,song,last_seen,device,browser FROM visitors "
            f"WHERE lat IS NOT NULL AND lng IS NOT NULL AND {sub} ORDER BY last_seen DESC LIMIT 1000",
            (start, end)).fetchall()
        map_points = [{"vid": r[0], "lat": r[1], "lng": r[2], "city": r[3] or "", "country": r[4] or "",
                       "activity": r[5] or "", "song": r[6] or "", "secs": int(now - (r[7] or now)),
                       "device": r[8] or "", "browser": r[9] or "", "live": (now - (r[7] or 0)) < LIVE_WINDOW}
                      for r in maprows]
    return {"range": {"start": start, "end": end}, "totals": totals, "live_users": live_users,
            "daily": daily, "hourly": hourly, "top_songs": top_songs, "top_yt": top_yt,
            "countries": countries, "cities": cities, "top_pages": top_pages, "referrers": referrers,
            "devices": devices, "browsers": browsers, "oses": oses, "map_points": map_points}

def visitor_detail(vid, limit=250):
    """One visitor's profile + their event timeline — powers the clickable map dots."""
    if not vid: return {"error": "no vid"}
    with _db_lock:
        v = _db.execute("""SELECT vid,first_seen,last_seen,ip,country,region,city,lat,lng,
                                  ua,device,browser,os,referrer,visits,pageviews,plays,activity,song
                           FROM visitors WHERE vid=?""", (vid,)).fetchone()
        evs = _db.execute("SELECT ts,type,path,song,meta FROM events WHERE vid=? ORDER BY ts DESC LIMIT ?",
                          (vid, limit)).fetchall()
    if not v: return {"error": "not found"}
    profile = {"vid": v[0], "first_seen": v[1], "last_seen": v[2], "ip": v[3] or "", "country": v[4] or "",
               "region": v[5] or "", "city": v[6] or "", "lat": v[7], "lng": v[8], "ua": v[9] or "",
               "device": v[10] or "", "browser": v[11] or "", "os": v[12] or "", "referrer": v[13] or "",
               "visits": v[14] or 0, "pageviews": v[15] or 0, "plays": v[16] or 0,
               "activity": v[17] or "", "song": v[18] or ""}
    events = [{"ts": t, "type": ty, "path": pa or "", "song": so or "", "meta": me or ""}
              for t, ty, pa, so, me in evs]
    return {"profile": profile, "events": events}

def prune_analytics():
    """Keep the tables from growing forever: drop old events + long-dead visitor rows."""
    now = time.time()
    with _db_lock:
        _db.execute("DELETE FROM events WHERE ts < ?", (now - 180*86400,))
        _db.execute("DELETE FROM visitors WHERE last_seen < ?", (now - 180*86400,))
        _db.commit()

# signed session cookie — identity only; entitlement ALWAYS comes from the DB
def _b64(b):  return base64.urlsafe_b64encode(b).decode().rstrip("=")
def _unb64(s):return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
def make_session(email):
    payload = _b64(json.dumps({"email": email.lower(), "iat": int(time.time())}).encode())
    sig = hmac.new(APP_SECRET, payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sig
def read_session(cookie):
    if not cookie or "." not in cookie: return None
    payload, _, sig = cookie.partition(".")
    good = hmac.new(APP_SECRET, payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, sig): return None
    try:    return json.loads(_unb64(payload)).get("email")
    except Exception: return None

# Stripe REST, stdlib only (no SDK dependency)
def stripe_request(method, path, params=None):
    url = "https://api.stripe.com/v1/" + path
    data = None
    if method == "POST" and params:
        data = urllib.parse.urlencode(params).encode()
    elif method == "GET" and params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + STRIPE_SECRET_KEY)
    if data: req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=12) as rsp:
        return json.load(rsp)

def verify_google_token(cred):
    """Verify a Google ID token (JWT) via Google's tokeninfo endpoint, which
    checks the signature and expiry for us. Returns a verified lowercased email
    or None. Keeps the relay dependency-free (no crypto library needed)."""
    if not cred or not GOOGLE_CLIENT_ID:
        return None
    try:
        url = "https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"id_token": cred})
        req = urllib.request.Request(url, headers={"User-Agent": "imicobo/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            info = json.load(r)
    except Exception:
        return None
    if info.get("aud") != GOOGLE_CLIENT_ID:
        return None
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return None
    if str(info.get("email_verified")).lower() not in ("true", "1"):
        return None
    email = (info.get("email") or "").strip().lower()
    return email or None

# ---- beta: the singing-game song catalog -------------------------------------
# Each song lives in its own folder under beta/songs/<slug>/ with FIXED filenames:
#   backing.mp3   original.mp3   pitch.json   lyrics.lrc   (+ optional title.txt)
# A song shows up ONLY when all four required files are present, so a half-uploaded
# song never appears half-broken. The old "<name>-instrument.mp3" style is still
# accepted as a fallback so existing songs keep working.
BETA_DIR = os.environ.get("BETA_DIR", "beta")
BETA_FIXED = {"instrument": "backing.mp3", "original": "original.mp3",
              "pitch": "pitch.json", "lyrics": "lyrics.lrc"}
BETA_SUFFIXES = {"instrument": "-instrument.mp3", "original": "-original.mp3",
                 "pitch": "-pitch.json", "lyrics": "-lyrics.lrc"}

def beta_metric(pmeta):
    """A single continuous 'hardness' number for a song's vocal melody.
    Songs are ranked against EACH OTHER (terciles) rather than against fixed
    thresholds, so the catalog always spreads across easy/medium/hard."""
    import math
    notes = pmeta.get("notes") if isinstance(pmeta, dict) else (pmeta if isinstance(pmeta, list) else None)
    if not notes:
        return None
    ms, durs, t0, t1 = [], [], None, None
    for n in notes:
        if not isinstance(n, dict):
            continue
        mi = n.get("midi", n.get("pitch"))
        if mi is None:
            continue
        try:
            mi = float(mi)
        except Exception:
            continue
        if mi > 127:
            mi = 69 + 12 * math.log2(mi / 440.0)
        ms.append(mi)
        t = n.get("t", n.get("time"))
        du = n.get("dur", n.get("duration", 0)) or 0
        durs.append(du)
        if t is not None:
            t0 = t if t0 is None else min(t0, t)
            t1 = (t + du) if t1 is None else max(t1, t + du)
    if not ms:
        return None
    rng = max(ms) - min(ms)                                   # vocal range, semitones
    span = (t1 - t0) if (t0 is not None and t1 and t1 > t0) else max(1, len(ms))
    nps = len(ms) / span                                     # notes per second
    avg = (sum(durs) / len(durs)) if durs else 0.5           # avg note length
    hi = max(ms)                                             # highest note
    return rng * 1.0 + nps * 3.0 + max(0, hi - 69) * 0.6 + max(0, 0.6 - avg) * 4.0

# Nursery / kids songs: shown with a "KIDS" badge + a Kids filter so parents and
# little ones can spot them instantly. Auto-detected from the title; a song can be
# forced on by dropping an (even empty) "kids.txt" into its folder, or forced off
# with a "kids.txt" whose first line is "no" / "off" / "0".
KIDS_SIGS = (
    "twinkle", "old macdonald", "row row row", "row your boat", "muffin man",
    "turkey in the straw", "jingle bells", "animal fair",
    "working on the railroad", "raining", "school day",
    "wheels on the bus", "baa baa", "mary had a little lamb", "london bridge",
    "itsy bitsy", "head shoulders", "hokey pokey", "if you re happy", "bingo",
    "five little", "abc song", "rock a bye", "mulberry bush", "ring around",
    "this old man", "farmer in the dell", "hot cross buns", "humpty dumpty",
)
def _norm_title(t):
    return " ".join("".join(c if c.isalnum() else " " for c in (t or "").lower()).split())
def _kids_flag(folder, title, files):
    """kids.txt in the folder forces it on (or off with 'no'/'off'/'0'); else auto."""
    if any(f.lower() == "kids.txt" for f in files):
        try:
            with open(os.path.join(folder, "kids.txt"), "r", encoding="utf-8") as kf:
                v = kf.read().strip().lower()
            return v not in ("no", "off", "0", "false")
        except Exception:
            return True
    t = _norm_title(title)
    return any(sig in t for sig in KIDS_SIGS)

def beta_scan_songs():
    base = os.path.join(BETA_DIR, "songs")
    out = []
    try:
        slugs = sorted(os.listdir(base))
    except OSError:
        return out
    for slug in slugs:
        d = os.path.join(base, slug)
        if not os.path.isdir(d) or slug.startswith((".", "_")):
            continue
        try:
            files = os.listdir(d)
        except OSError:
            continue
        found, fnames = {}, {}
        for kind in BETA_FIXED:
            fixed, suf = BETA_FIXED[kind], BETA_SUFFIXES[kind]
            match = fixed if fixed in files else next((f for f in files if f.endswith(suf)), None)
            if match:
                fnames[kind] = match
                found[kind] = "/" + "/".join(
                    quote(x) for x in (BETA_DIR, "songs", slug, match))
        if len(found) != 4:
            continue  # must have all four to be playable
        # title: title.txt first, then a "song"/"title" field in pitch.json, then the folder name
        title = None
        try:
            with open(os.path.join(d, "title.txt"), "r", encoding="utf-8") as tf:
                title = tf.read().strip().splitlines()[0].strip() or None
        except Exception:
            pass
        # load the pitch melody once — used for the title fallback AND difficulty
        pmeta = None
        try:
            with open(os.path.join(d, fnames["pitch"]), "r", encoding="utf-8") as pf:
                pmeta = json.load(pf)
        except Exception:
            pmeta = None
        if not title and isinstance(pmeta, dict):
            title = pmeta.get("song") or pmeta.get("title")
        if not title:
            title = slug.replace("_", " ").replace("-", " ").strip().title()
        # difficulty: optional difficulty.txt override (easy/medium/hard), else auto
        difficulty = None
        try:
            with open(os.path.join(d, "difficulty.txt"), "r", encoding="utf-8") as df:
                v = df.read().strip().lower()
                if v in ("easy", "medium", "hard"):
                    difficulty = v
        except Exception:
            pass
        metric = beta_metric(pmeta)   # tier assigned after the loop, by rank
        # cover: any image in the folder (prefer one literally named cover.*)
        imgs = [f for f in files if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))]
        cover_file = next((f for f in imgs if os.path.splitext(f)[0].lower() == "cover"),
                          imgs[0] if imgs else None)
        cover = ("/" + "/".join(quote(x) for x in (BETA_DIR, "songs", slug, cover_file))) if cover_file else None
        out.append({"id": slug, "title": title, "cover": cover,
                    "difficulty": difficulty, "kids": _kids_flag(d, title, files),
                    "_m": metric,
                    "instrument": found["instrument"], "original": found["original"],
                    "pitch": found["pitch"], "lyrics": found["lyrics"]})
    # assign easy/medium/hard by RELATIVE rank (terciles) for songs without an override
    auto = [o for o in out if not o.get("difficulty")]
    scored = sorted((o for o in auto if o.get("_m") is not None), key=lambda o: o["_m"])
    n = len(scored)
    for i, o in enumerate(scored):
        frac = (i / n) if n > 1 else 0.0
        o["difficulty"] = "easy" if frac < 1/3 else "medium" if frac < 2/3 else "hard"
    for o in auto:
        if not o.get("difficulty"):
            o["difficulty"] = "medium"          # songs with no usable notes
    for o in out:
        o.pop("_m", None)
    return out


def stripe_webhook_ok(raw_bytes, sig_header):
    if not STRIPE_WEBHOOK_SECRET or not sig_header: return False
    parts = dict(p.split("=", 1) for p in sig_header.split(",") if "=" in p)
    t, v1 = parts.get("t"), parts.get("v1")
    if not t or not v1: return False
    signed = t.encode() + b"." + raw_bytes
    good = hmac.new(STRIPE_WEBHOOK_SECRET.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(good, v1)


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _json_cookie(self, obj, cookie, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", cookie)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _q(self, u, name, default=""):
        return parse_qs(u.query).get(name, [default])[0]

    def _code(self, u):
        return self._q(u, "code")

    def _client_ip(self):
        xff = self.headers.get("X-Forwarded-For", "")
        if xff:
            return xff.split(",")[0].strip()
        return self.client_address[0] if self.client_address else "?"

    def _cookie(self, name):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name: return v
        return None

    def _session_email(self):
        return read_session(self._cookie("imb_session"))

    def _free_ident(self):
        # per-account when signed in (incognito-proof), else per client IP
        em = self._session_email()
        return ("u:" + em.lower()) if em else ("ip:" + self._client_ip())

    def _base_url(self):
        proto = self.headers.get("X-Forwarded-Proto", "http")
        return f"{proto}://{self.headers.get('Host', 'localhost')}"

    def _redirect(self, location, set_cookie=None):
        self.send_response(302)
        self.send_header("Location", location)
        if set_cookie: self.send_header("Set-Cookie", set_cookie)
        self.end_headers()

    def _session_set_cookie(self, email):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
        return (f"imb_session={make_session(email)}; Path=/; Max-Age=15552000; "
                f"HttpOnly; SameSite=Lax{secure}")

    def do_OPTIONS(self):
        self._json({"ok": True})

    def _guard(self, fn):
        """Run a route handler so a bug can never crash the connection into a
        Caddy 502. On error: log the full traceback (visible in the relay logs
        / journalctl) and return a clean 500 instead of a dropped socket."""
        try:
            fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            import traceback, sys
            traceback.print_exc(); sys.stderr.flush()
            try:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b'{"error":"server error"}')
            except Exception:
                pass

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        self._guard(self._route_GET)

    def _route_GET(self):
        u = urlparse(self.path)
        p = u.path

        # ---- accounts / paywall ----
        if p == "/api/me":
            email = self._session_email()
            ok, until, product = entitlement(email)
            mode = ("live" if STRIPE_SECRET_KEY.startswith("sk_live")
                    else "test" if STRIPE_SECRET_KEY.startswith("sk_test")
                    else "off")
            labels = {"day": "Day Pass", "quarter": "3-Month Pass", "year": "Ad-Free (1 year)"}
            return self._json({"entitled": ok, "until": until,
                               "plan": product,
                               "plan_label": labels.get(product, "Pass") if product else None,
                               "email": email, "free_songs": FREE_SONGS,
                               "free_remaining": free_remaining(self._free_ident()),
                               "has_password": has_password(email),
                               "google_client_id": GOOGLE_CLIENT_ID,
                               "admin": is_admin(email),
                               "stripe_mode": mode})

        # ---- admin dashboard data (your account only) ----
        if p == "/api/admin/stats":
            if not is_admin(self._session_email()):
                return self._json({"error": "unauthorized"}, 403)
            def _n(name):
                try: return float(self._q(u, name))
                except Exception: return None
            return self._json(admin_stats(_n("from"), _n("to"), int(_n("tz") or 0)))

        # ---- one visitor's full interaction timeline (for the clickable map dots) ----
        if p == "/api/admin/visitor":
            if not is_admin(self._session_email()):
                return self._json({"error": "unauthorized"}, 403)
            return self._json(visitor_detail(self._q(u, "vid")))

        # ---- beta singing game: list playable songs (folders with all 4 files) ----
        if p == "/api/beta/songs":
            return self._json({"songs": beta_scan_songs()})

        # ---- leaderboards ----
        if p == "/api/leaderboard":
            scope = self._q(u, "scope", "month")
            return self._json({"scope": scope,
                               "entries": leaderboard(scope, self._q(u, "song", ""), self._q(u, "limit", "10"))})

        # preview where a score would place on a song (no write), for the end-of-song celebration
        if p == "/api/rank":
            try: sc = int(float(self._q(u, "score", "0")))
            except Exception: sc = 0
            return self._json(song_ranks(self._q(u, "song", ""), sc,
                                         self._q(u, "country", "").upper()[:2], self._q(u, "city", "")[:40]))

        # Stripe returns the paid user here; confirm payment, unlock this browser.
        # The customer has ALREADY paid by this point, so this must never error
        # out to a 502 — on any failure we log it and bounce to a working page
        # (the Stripe webhook is the reliable backstop that grants access).
        if p == "/paid":
            sid = self._q(u, "session_id")
            if not sid or not STRIPE_SECRET_KEY:
                return self._redirect(self._base_url() + "/?checkout=error")
            try:
                s = stripe_request("GET", "checkout/sessions/" + sid)
                if s.get("payment_status") == "paid":
                    email = ((s.get("customer_details") or {}).get("email") or "").lower()
                    product = (s.get("metadata") or {}).get("product", "year")
                    if email:
                        grant_access(email, product, sid, PLAN_SECONDS.get(product, 86400))
                        if (s.get("metadata") or {}).get("consent") == "1":
                            try: set_consent(email, True)
                            except Exception: pass
                        return self._redirect(self._base_url() + "/?welcome=1",
                                              self._session_set_cookie(email))
                return self._redirect(self._base_url() + "/?checkout=incomplete")
            except Exception:
                import traceback; traceback.print_exc()
                # Paid, but we couldn't finalize here — the webhook will grant it.
                return self._redirect(self._base_url() + "/?welcome=pending")

        # Email verification link → confirm, sign in, bounce home.
        if p == "/verify":
            email = use_token(self._q(u, "token"), "verify")
            if not email:
                return self._redirect(self._base_url() + "/?verify=bad")
            set_verified(email)
            return self._redirect(self._base_url() + "/?verified=1",
                                  self._session_set_cookie(email))

        # Password-reset link → serve the small reset form (posts to /api/reset).
        if p == "/reset":
            try:
                with open("reset.html", "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers(); self.wfile.write(body); return
            except Exception:
                return self._json({"error": "reset page missing"}, 404)

        # ---- karaoke: resolve one song title -> one playable video id ----
        if p == "/resolve":
            q = self._q(u, "q").strip()
            if not q:
                return self._json({"error": "missing q"}, 400)
            if not YT_API_KEY:
                return self._json({"nokey": True})
            key = "resolve:" + q.lower()
            hit = cache_get(key)
            if hit is not None:
                return self._json({"id": hit, "cached": True})
            try:
                res = yt_search(q, limit=1)
                vid = res[0]["id"] if res else None
                cache_put(key, vid)
                return self._json({"id": vid})
            except Exception as e:
                return self._json({"error": "youtube unavailable", "detail": str(e)}, 502)

        # ---- karaoke: full search results for the search bar ----
        if p == "/search":
            q = self._q(u, "q").strip()
            if not q:
                return self._json({"results": []})
            if not YT_API_KEY:
                return self._json({"results": [], "nokey": True})
            key = "search:" + q.lower()
            hit = cache_get(key)
            if hit is not None:
                return self._json({"results": hit, "cached": True})
            try:
                res = yt_search(q, limit=10)
                cache_put(key, res)
                return self._json({"results": res})
            except Exception as e:
                return self._json({"results": [], "error": str(e)}, 502)

        # ---- karaoke: album artwork for a card (free, no key) ----
        if p == "/art":
            t = self._q(u, "t").strip()
            a = self._q(u, "a").strip()
            if not t:
                return self._json({"url": None})
            ck = "art:" + (t + "|" + a).lower()
            hit = cache_get(ck)
            if hit is not None:
                return self._json({"url": hit or None, "cached": True})
            try:
                art = itunes_art(t, a)
            except Exception:
                art = None
            cache_put(ck, art or "")
            return self._json({"url": art})

        # ---- universal-link plumbing (smart QR) ----
        # Apple fetches this to learn the app owns imicobo.com/j links.
        if p in ("/.well-known/apple-app-site-association", "/apple-app-site-association"):
            try:
                with open("aasa.json", "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers(); self.wfile.write(body); return
            except Exception:
                return self._json({"error": "aasa missing"}, 404)

        # The QR points here. If the iOS app is installed, iOS opens it directly
        # (this page never loads). Otherwise this page routes to the App Store
        # (iPhone) or the browser mic (Android / desktop).
        if p == "/j":
            try:
                with open("join.html", "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers(); self.wfile.write(body); return
            except Exception:
                return self._json({"error": "join page missing"}, 404)

        # ---- mic pairing ----
        if p == "/ping":
            return self._json({"app": "imicobo", "version": 2,
                               "digits": CODE_DIGITS, "maxMics": MAX_MICS})

        # screen polls the room: who's connected + whose offer is ready
        if p == "/session":
            code = self._code(u)
            with lock:
                room = sessions.get(code)
                if not room:
                    return self._json({"active": False})
                room["created"] = time.time()        # heartbeat: open screen never expires
                return self._json({"active": True, "max": MAX_MICS,
                                   "mics": _roster(room)})

        # one mic's offer (screen reads) / answer (phone reads)
        if p in ("/offer", "/answer"):
            code = self._code(u)
            mic = self._q(u, "mic") or "1"
            with lock:
                room = sessions.get(code)
                m = room["mics"].get(mic) if room else None
                return self._json({"sdp": m.get(p.strip("/")) if m else None})

        # pretty URLs for the legal pages (linked from the paywall + footer,
        # and required by the Google OAuth consent screen)
        LEGAL = {"/privacy-policy": "privacy.html", "/privacy": "privacy.html",
                 "/terms": "terms.html", "/terms-of-service": "terms.html"}
        if p in LEGAL:
            try:
                with open(LEGAL[p], "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers(); self.wfile.write(body); return
            except Exception:
                return self._json({"error": "page missing"}, 404)

        # ---- static files (index.html, connect.html, qr.js, ...) ----
        name = p.lstrip("/") or "index.html"
        name = os.path.normpath(name)
        ALLOWED = (".html", ".js", ".css", ".svg", ".png", ".ico", ".jpg", ".webmanifest")
        if (name.startswith("..") or os.path.isabs(name) or "/" in name
                or not name.endswith(ALLOWED)):
            return self._json({"error": "not found"}, 404)
        if os.path.isfile(name):
            ctype = ("text/html" if name.endswith(".html")
                     else "application/javascript" if name.endswith(".js")
                     else "text/css" if name.endswith(".css")
                     else "image/svg+xml" if name.endswith(".svg")
                     else "image/x-icon" if name.endswith(".ico")
                     else "image/png" if name.endswith(".png")
                     else "image/jpeg" if name.endswith(".jpg")
                     else "application/manifest+json" if name.endswith(".webmanifest")
                     else "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with open(name, "rb") as f:
                self.wfile.write(f.read())
            return
        self._json({"error": "not found"}, 404)

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        self._guard(self._route_POST)

    def _route_POST(self):
        u = urlparse(self.path)
        p = u.path
        n = int(self.headers.get("Content-Length", 0))
        raw_bytes = self.rfile.read(n) if n else b""
        raw = raw_bytes.decode("utf-8", "replace")

        # ---- sign in with Google (ID-token flow) ----
        if p == "/api/auth/google":
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            email = verify_google_token(body.get("credential"))
            if not email:
                return self._json({"error": "Sign-in failed."}, 401)
            ok, until, _ = entitlement(email)
            return self._json_cookie(
                {"ok": True, "entitled": ok, "until": until, "email": email},
                self._session_set_cookie(email))

        # ---- submit a leaderboard score (open entry, basic spam/profanity guards) ----
        if p == "/api/score":
            if not score_rate_ok(self._client_ip()):
                return self._json({"error": "Too many submissions — try again in a bit."}, 429)
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            name, err = clean_name(body.get("name"))
            if err: return self._json({"error": err}, 400)
            song  = (body.get("song_id") or "")[:80]
            title = (body.get("song_title") or "")[:120]
            try:    sc  = int(float(body.get("score") or 0))
            except Exception: sc = -1
            try:    acc = max(0, min(100, int(float(body.get("accuracy") or 0))))
            except Exception: acc = 0
            if not song or sc < 0 or sc > _MAX_SCORE:
                return self._json({"error": "Invalid score."}, 400)
            country = ((body.get("country") or "")[:2]).upper()
            city = "".join(ch for ch in (body.get("city") or "").strip() if ch.isprintable())[:40]
            record_score(song, title, name, sc, acc, country, city)
            return self._json({"ok": True, "name": name, "ranks": song_ranks(song, sc, country, city)})

        # ---- analytics beacon (tiny, anonymous: a random visitor id + country, never an IP) ----
        if p == "/api/track":
            if not track_rate_ok(self._client_ip()):
                return self._json({"ok": False})
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            vid = "".join(ch for ch in (body.get("vid") or "") if ch.isalnum() or ch in "-_")[:40]
            typ = body.get("type") or "pageview"
            if typ not in ("pageview", "ping", "song_start", "song_end", "mic_connect", "yt_play"): typ = "pageview"
            if not vid: return self._json({"ok": False})
            def _num(v):
                try: return round(float(v), 4)
                except Exception: return None
            track_event(vid, typ, (body.get("path") or "")[:120],
                        (body.get("song") or "")[:120], ((body.get("country") or "")[:2]).upper(),
                        ip=self._client_ip(), ua=self.headers.get("User-Agent", ""),
                        referrer=(body.get("ref") or "")[:200], city=(body.get("city") or "")[:60],
                        region=(body.get("region") or "")[:60],
                        lat=_num(body.get("lat")), lng=_num(body.get("lng")))
            return self._json({"ok": True})

        # ---- consume one play; the SERVER is the source of truth for the free limit ----
        if p == "/api/play/consume":
            email = self._session_email()
            ok, _, _ = entitlement(email)
            if ok:
                return self._json({"allowed": True, "entitled": True, "free_remaining": FREE_SONGS})
            allowed, rem = free_consume(self._free_ident())
            return self._json({"allowed": allowed, "entitled": False, "free_remaining": rem})

        # ---- sign out: clear the session cookie ----
        if p == "/api/logout":
            return self._json_cookie(
                {"ok": True},
                "imb_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")

        # ---- email + password: create an account (sends a verify link) ----
        if p == "/api/signup":
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            email = (body.get("email") or "").strip().lower()
            pw    = body.get("password") or ""
            if not valid_email(email):
                return self._json({"error": "Enter a valid email address."}, 400)
            if len(pw) < 8:
                return self._json({"error": "Password must be at least 8 characters."}, 400)
            if not SMTP_PASS:
                return self._json({"error": "Email sign-up isn't set up yet — try Google sign-in."}, 503)
            existing = get_user(email)
            if existing and existing[2]:          # already verified
                return self._json({"error": "That email already has an account — try signing in."}, 409)
            if not existing:
                create_user(email, pw)
            else:
                reset_unverified(email, pw)   # unconfirmed account: update pw, stay unverified
            if body.get("consent"): set_consent(email, True)
            send_verify_email(email, self._base_url())
            return self._json({"ok": True, "needs_verify": True,
                               "message": "Check your inbox to confirm your email, then sign in."})

        # ---- email + password: sign in ----
        if p == "/api/login":
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            email = (body.get("email") or "").strip().lower()
            pw    = body.get("password") or ""
            u = get_user(email)
            if not u or not verify_pw(pw, u[1]):
                return self._json({"error": "Wrong email or password."}, 401)
            if not u[2]:
                return self._json({"error": "unverified",
                                   "message": "Please confirm your email first — check your inbox."}, 403)
            ok, until, _ = entitlement(email)
            return self._json_cookie(
                {"ok": True, "entitled": ok, "until": until, "email": email},
                self._session_set_cookie(email))

        # ---- resend the verification email ----
        if p == "/api/resend":
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            email = (body.get("email") or "").strip().lower()
            u = get_user(email)
            if u and not u[2] and SMTP_PASS:
                send_verify_email(email, self._base_url())
            return self._json({"ok": True, "message": "If that account needs confirming, we sent a new link."})

        # ---- set a password while signed in (claim account after Stripe checkout) ----
        if p == "/api/set-password":
            email = self._session_email()
            if not email:
                return self._json({"error": "Not signed in."}, 401)
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            pw = body.get("password") or ""
            if len(pw) < 8:
                return self._json({"error": "Password must be at least 8 characters."}, 400)
            upsert_password(email, pw)
            return self._json({"ok": True, "message": "Password saved — you can now sign in anywhere."})

        # ---- forgot password: email a reset/claim link (no account enumeration) ----
        # Works for existing accounts AND paid-but-passwordless emails (Stripe guests).
        if p == "/api/forgot":
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            email = (body.get("email") or "").strip().lower()
            if valid_email(email) and (get_user(email) or has_grant(email)) and SMTP_PASS:
                send_reset_email(email, self._base_url())
            return self._json({"ok": True,
                               "message": "If that email has an account or a pass, we sent a link to set your password."})

        # ---- reset password with a token from the email link ----
        if p == "/api/reset":
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            pw = body.get("password") or ""
            if len(pw) < 8:
                return self._json({"error": "Password must be at least 8 characters."}, 400)
            email = use_token(body.get("token"), "reset")
            if not email:
                return self._json({"error": "This reset link is invalid or expired."}, 400)
            upsert_password(email, pw)     # creates a verified account if none existed
            ok, until, _ = entitlement(email)
            return self._json_cookie(
                {"ok": True, "entitled": ok, "until": until, "email": email},
                self._session_set_cookie(email))

        # ---- paywall: create a Stripe Checkout session ----
        if p == "/api/checkout":
            if not STRIPE_SECRET_KEY:
                return self._json({"error": "Payments aren't set up yet."}, 503)
            try:    body = json.loads(raw) if raw else {}
            except Exception: body = {}
            plan = body.get("plan")
            if plan not in ("day", "quarter", "year"):
                plan = "day"
            price = {"day": PRICE_DAY, "quarter": PRICE_QUARTER, "year": PRICE_YEAR}[plan]
            if not price:
                return self._json({"error": "That plan isn't set up yet."}, 503)
            base = self._base_url()
            params = {
                "mode": "payment",
                "line_items[0][price]": price,
                "line_items[0][quantity]": "1",
                "success_url": base + "/paid?session_id={CHECKOUT_SESSION_ID}",
                "cancel_url":  base + "/?checkout=cancel",
                "metadata[product]": plan,
                "metadata[consent]": "1" if body.get("consent") else "0",
                "allow_promotion_codes": "true",
            }
            # If signed in, tie the purchase to that account's email.
            signed_in = self._session_email()
            if signed_in:
                params["customer_email"] = signed_in
            try:
                s = stripe_request("POST", "checkout/sessions", params)
                return self._json({"url": s["url"]})
            except Exception as e:
                return self._json({"error": "Couldn't start checkout.", "detail": str(e)}, 502)

        # ---- paywall: Stripe webhook (reliable backstop for granting access) ----
        if p == "/api/stripe/webhook":
            if not stripe_webhook_ok(raw_bytes, self.headers.get("Stripe-Signature", "")):
                return self._json({"error": "bad signature"}, 400)
            try:    event = json.loads(raw)
            except Exception: return self._json({"error": "bad json"}, 400)
            if event.get("type") == "checkout.session.completed":
                s = event["data"]["object"]
                email = ((s.get("customer_details") or {}).get("email") or "").lower()
                product = (s.get("metadata") or {}).get("product", "day")
                if email and s.get("payment_status") == "paid":
                    grant_access(email, product, s.get("id", "wh_%f" % time.time()),
                                 PLAN_SECONDS.get(product, 86400))
                    if (s.get("metadata") or {}).get("consent") == "1":
                        set_consent(email, True)
            return self._json({"received": True})

        # screen opens / resumes a room
        if p == "/session":
            want = self._code(u)
            _ips = lan_ips()
            host = f"{_ips[0]}:{PORT}" if _ips else None
            with lock:
                now = time.time()
                for c in [c for c, s in sessions.items() if now - s["created"] > SESSION_TTL]:
                    sessions.pop(c, None)
                # Resume a remembered code (fresh, empty roster for a reload),
                # recreate it if the server forgot it, else mint a new one.
                if want and want in sessions:
                    sessions[want] = {"created": now, "mics": {}}
                    return self._json({"code": want, "digits": CODE_DIGITS,
                                       "max": MAX_MICS, "host": host, "resumed": True})
                if want and len(want) == CODE_DIGITS and want.isdigit():
                    sessions[want] = {"created": now, "mics": {}}
                    return self._json({"code": want, "digits": CODE_DIGITS,
                                       "max": MAX_MICS, "host": host, "recreated": True})
                lo, hi = 10 ** (CODE_DIGITS - 1), 10 ** CODE_DIGITS - 1
                code = str(random.randint(lo, hi))
                for _ in range(50):
                    if code not in sessions:
                        break
                    code = str(random.randint(lo, hi))
                sessions[code] = {"created": now, "mics": {}}
                return self._json({"code": code, "digits": CODE_DIGITS, "max": MAX_MICS, "host": host})

        # a phone joins the room -> gets its own mic id (or "party full")
        if p == "/join":
            ip = self._client_ip()
            now = time.time()
            with join_lock:
                hits = [t for t in join_hits.get(ip, []) if now - t < 60]
                if len(hits) >= JOIN_LIMIT_PER_MIN:
                    join_hits[ip] = hits
                    return self._json({"ok": False,
                                       "error": "Too many attempts. Please wait a minute."}, 429)
                hits.append(now)
                join_hits[ip] = hits
            code = self._code(u)
            name = self._q(u, "name")[:24]
            with lock:
                room = sessions.get(code)
                if not room:
                    return self._json({"ok": False, "error": "That code isn't valid."}, 404)
                mic = _assign_mic_id(room)
                if mic is None:
                    return self._json({"ok": False,
                                       "error": f"This screen is full ({MAX_MICS} singers)."}, 409)
                room["mics"][mic] = {"name": name, "offer": None,
                                     "answer": None, "created": now}
                return self._json({"ok": True, "mic": mic,
                                   "count": len(room["mics"]), "max": MAX_MICS})

        # a mic posts its offer (phone) or answer (screen)
        if p in ("/offer", "/answer"):
            code = self._code(u)
            mic = self._q(u, "mic") or "1"
            with lock:
                room = sessions.get(code)
                m = room["mics"].get(mic) if room else None
                if not m:
                    return self._json({"ok": False}, 404)
                m[p.strip("/")] = raw
            return self._json({"ok": True})

        # a phone leaves -> free just its slot; others stay connected
        if p == "/leave":
            code = self._code(u)
            mic = self._q(u, "mic")
            with lock:
                room = sessions.get(code)
                if room and mic in room["mics"]:
                    room["mics"].pop(mic, None)
            return self._json({"ok": True})

        # screen tears the whole room down (or one mic if ?mic= given)
        if p == "/cancel":
            code = self._code(u)
            mic = self._q(u, "mic")
            with lock:
                if mic:
                    room = sessions.get(code)
                    if room:
                        room["mics"].pop(mic, None)
                else:
                    sessions.pop(code, None)
            return self._json({"ok": True})

        self._json({"error": "not found"}, 404)

    def log_message(self, *a):
        pass


def lan_ips():
    found = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80)); found.append(s.getsockname()[0]); s.close()
    except Exception:
        pass
    ok = lambda i: not (i.startswith("127.") or i.startswith("192.0.0.")
                        or i.startswith("169.254."))
    rank = lambda i: 0 if i.startswith("10.") else (1 if i.startswith("192.168.") else 2)
    return sorted(set(i for i in found if ok(i)), key=rank)


if __name__ == "__main__":
    load_cache()
    ips = lan_ips()
    print("\n  iMicobo — karaoke + multi-mic relay")
    print("  ───────────────────────────────────")
    print(f"  Open on this computer / TV:  http://localhost:{PORT}/")
    if ips:
        print(f"  Or from another device:      http://{ips[0]}:{PORT}/")
    print(f"  Up to {MAX_MICS} phones can share one screen code.")
    print(f"  YouTube key: {'set ✓ (in-app search + playback)' if YT_API_KEY else 'NOT set — search opens YouTube instead'}")
    _smode = ("LIVE ✓" if STRIPE_SECRET_KEY.startswith("sk_live")
              else "TEST (sandbox) ✓ — card 4242 4242 4242 4242" if STRIPE_SECRET_KEY.startswith("sk_test")
              else "NOT set — paywall is free-tier only")
    print(f"  Stripe:      {_smode}")
    print(f"  Google auth: {'client id set ✓' if GOOGLE_CLIENT_ID else 'NOT set'}")
    print(f"  App secret:  {'set ✓' if APP_SECRET != b'dev-insecure-change-me' else 'DEFAULT — set APP_SECRET before production'}")
    print(f"  Cache file:  {CACHE_FILE} ({len(cache)} entries)")
    print("\n  Ctrl-C to stop.\n")
    threading.Thread(target=_session_janitor, daemon=True).start()   # self-clean idle rooms forever
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
