"""
webapp.py — AI CS2 Analyst web app (accounts + saved reports).

Sign up (with your in-game name), log in, upload a demo, and your round-by-round
death review is saved to your profile forever. Compressed FACEIT demos
(.zst/.gz/.bz2) are auto-extracted. Reuses the whole validated pipeline.

Run:
    ./.venv/Scripts/python.exe -m uvicorn webapp:app --port 8000
"""

import datetime
import hashlib
import html as _html
import os
import re
import time
import traceback
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse, Response)
from starlette.middleware.sessions import SessionMiddleware

import context_pack
import core
import coach
import faceit
import replay
import report_html
import skills as skillmod
import store

VERSION = "growth-1"

store.init()
app = FastAPI(title="AI CS2 Analyst")
app.add_middleware(SessionMiddleware, secret_key=store.session_secret(),
                   max_age=60 * 60 * 24 * 30)

JOBS: dict[str, dict] = {}
POOL = ThreadPoolExecutor(max_workers=1)
UPLOAD = Path(__file__).parents[2] / "uploads"
UPLOAD.mkdir(exist_ok=True)

OUR_HOST = "cs2demoanalysis.com"  # internal navigations don't count as referrers
_TRACK_SKIP = ("/api", "/favicon", "/version", "/stats", "/static", "/logout",
               "/auth", "/radar", "/og.png", "/robots", "/sitemap")
_RADAR_IMG = Path(__file__).parents[2] / "radars" / "img"

# --- Google sign-in (dormant until GOOGLE_CLIENT_ID/SECRET are set) ---
try:
    from authlib.integrations.starlette_client import OAuth as _OAuth
except Exception:  # authlib not installed (e.g. minimal local env)
    _OAuth = None

_G_ID = os.getenv("GOOGLE_CLIENT_ID", "")
_G_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_ENABLED = bool(_OAuth and _G_ID and _G_SECRET)
oauth = None
if GOOGLE_ENABLED:
    oauth = _OAuth()
    oauth.register(
        name="google",
        client_id=_G_ID, client_secret=_G_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


# Steam OpenID needs no credentials — "Sign in through Steam" works out of the
# box. An optional STEAM_API_KEY only enriches the profile (display name).
STEAM_ENABLED = os.getenv("STEAM_LOGIN", "1") != "0"


def _steam_button() -> str:
    if not STEAM_ENABLED:
        return ""
    s = ('<svg width=19 height=19 viewBox="0 0 32 32" style="flex:0 0 auto" '
         'fill="currentColor"><path d="M16 2C8.4 2 2.2 7.8 2 15.1l7.5 3.1c.6-.4 '
         '1.4-.7 2.2-.7h.3l3.3-4.8v-.1c0-2.9 2.4-5.3 5.3-5.3s5.3 2.4 5.3 5.3-2.4 '
         '5.3-5.3 5.3h-.1l-4.7 3.4v.3c0 2.2-1.8 4-4 4-1.9 0-3.6-1.4-3.9-3.2l-5.3-'
         '2.2C6.5 26 10.8 30 16 30c7.7 0 14-6.3 14-14S23.7 2 16 2z"/>'
         '<path d="M10.5 23.4l-1.7-.7c.3.6.8 1.2 1.5 1.4 1.5.6 3.2-.1 3.8-1.6.3-.7.3-'
         '1.5 0-2.2s-.9-1.3-1.6-1.6c-.7-.3-1.4-.3-2.1 0l1.8.7c1.1.5 1.6 1.7 1.2 '
         '2.8s-1.7 1.6-2.9 1.2z"/><path d="M23.3 12.6c0-1.9-1.6-3.5-3.5-3.5s-3.5 '
         '1.6-3.5 3.5 1.6 3.5 3.5 3.5 3.5-1.6 3.5-3.5zm-6.1 0c0-1.5 1.2-2.6 2.6-'
         '2.6 1.5 0 2.6 1.2 2.6 2.6s-1.2 2.7-2.6 2.7c-1.5 0-2.6-1.2-2.6-2.7z"/>'
         '</svg>')
    return (
        '<a class="btn full" href="/auth/steam" '
        'style="display:flex;align-items:center;justify-content:center;gap:10px;'
        'background:#171a21;color:#fff;margin-top:8px">' + s +
        'Sign in through Steam</a>')


def _google_button() -> str:
    if not GOOGLE_ENABLED:
        return ""
    g = ('<svg width=18 height=18 viewBox="0 0 48 48" style="flex:0 0 auto">'
         '<path fill="#4285F4" d="M45 24c0-1.6-.1-3.1-.4-4.6H24v9h11.8c-.5 2.7-2 5-4.3 6.6v5.5h7C42.7 36.4 45 30.7 45 24z"/>'
         '<path fill="#34A853" d="M24 46c5.8 0 10.7-1.9 14.3-5.2l-7-5.5c-1.9 1.3-4.4 2.1-7.3 2.1-5.6 0-10.4-3.8-12.1-8.9H4.6v5.6C8.2 41.1 15.5 46 24 46z"/>'
         '<path fill="#FBBC05" d="M11.9 28.5c-.4-1.3-.7-2.6-.7-4.5s.3-3.2.7-4.5v-5.6H4.6C3.6 16.8 3 20.3 3 24s.6 7.2 1.6 10.1l7.3-5.6z"/>'
         '<path fill="#EA4335" d="M24 11.4c3.2 0 6 1.1 8.2 3.2l6.1-6.1C34.7 5.1 29.8 3 24 3 15.5 3 8.2 7.9 4.6 14.9l7.3 5.6c1.7-5.1 6.5-9.1 12.1-9.1z"/>'
         '</svg>')
    return (
        '<a class="btn ghost full" href="/auth/google" '
        'style="display:flex;align-items:center;justify-content:center;gap:10px;'
        'margin-top:8px">' + g + 'Continue with Google</a>')


def _social_buttons() -> str:
    btns = _steam_button() + _google_button()
    if not btns:
        return ""
    return btns + ('<div class=small style="text-align:center;margin:16px 0 4px;'
                   'color:var(--faint)">or with email</div>')


def _ref_label(request: Request) -> str:
    """A clean referrer label: an explicit ?ref= wins (for UTM-style links),
    else the external site that linked here, else '(direct)'."""
    tag = (request.query_params.get("ref") or "").strip().lower()
    if tag:
        return tag[:60]
    raw = request.headers.get("referer", "")
    if raw:
        host = urllib.parse.urlparse(raw).netloc.lower().replace("www.", "")
        if host and OUR_HOST not in host:
            return host[:60]
    return "(direct)"


@app.middleware("http")
async def _track(request: Request, call_next):
    resp = await call_next(request)
    try:
        p = request.url.path
        if (request.method == "GET" and resp.status_code < 400
                and not any(p.startswith(s) for s in _TRACK_SKIP)):
            xff = request.headers.get("x-forwarded-for", "")
            ip = (xff.split(",")[0].strip() if xff
                  else (request.client.host if request.client else ""))
            visitor = hashlib.sha256(
                (store.session_secret() + "|" + ip).encode()).hexdigest()[:16]
            ts = time.time()
            day = datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%d")
            store.record_view(ts, day, p[:200], _ref_label(request), visitor)
    except Exception:  # analytics must never break a page
        pass
    return resp


def is_admin(request: Request) -> bool:
    u = user(request)
    admin = os.getenv("ADMIN_EMAIL", "").strip().lower()
    return bool(u and admin and u["email"].lower() == admin)


def esc(s) -> str:
    return _html.escape(str(s if s is not None else ""))


def user(request: Request) -> dict | None:
    uid = request.session.get("uid")
    return store.user_by_id(uid) if uid else None


STYLE = """
:root{--bg:#0b0e13;--surface:#141821;--surface2:#1b212c;--line:#2a3340;
--ink:#e6ebf2;--muted:#8a97a8;--faint:#5b6675;--ct:#5aa9f0;--t:#e0a53d;
--good:#3fb950;--crit:#e5484d;
--mono:ui-monospace,"Cascadia Code","SF Mono",Menlo,Consolas,monospace;
--sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--ink);font-family:var(--sans);margin:0;
min-height:100vh;line-height:1.55;
background-image:linear-gradient(var(--line) 1px,transparent 1px),
linear-gradient(90deg,var(--line) 1px,transparent 1px);
background-size:44px 44px;background-position:center}
a{color:var(--ct);text-decoration:none}
.nav{display:flex;align-items:center;gap:14px;max-width:960px;margin:0 auto;
padding:18px 18px 0}
.brand{display:inline-flex;align-items:center;gap:9px;
font-family:var(--mono);font-size:13px;letter-spacing:.22em;
text-transform:uppercase;color:var(--ct);font-weight:700}
.brand .logo{width:24px;height:24px;flex:0 0 auto;
filter:drop-shadow(0 0 6px rgba(90,169,240,.35))}
.nav .sp{flex:1}
.nav .who{font-family:var(--mono);font-size:12px;color:var(--muted)}
.wrap{max-width:960px;margin:0 auto;padding:clamp(22px,5vw,46px) 18px}
.narrow{max-width:520px}
.eyebrow{font-family:var(--mono);font-size:12px;letter-spacing:.28em;
text-transform:uppercase;color:var(--ct);margin:0 0 12px}
h1{font-size:clamp(26px,5vw,40px);font-weight:760;letter-spacing:-.02em;
line-height:1.1;margin:0 0 12px;text-wrap:balance}
h1 .hl{color:var(--ct)}
.lede{font-size:16px;color:#cdd5e0;margin:0 0 26px;text-wrap:balance}
.card{background:var(--surface);border:1px solid var(--line);border-radius:12px;
padding:22px}
label{font-family:var(--mono);font-size:11px;letter-spacing:.14em;
text-transform:uppercase;color:var(--muted);display:block;margin:14px 0 6px}
input{width:100%;background:var(--bg);border:1px solid var(--line);
border-radius:8px;color:var(--ink);font-family:var(--sans);font-size:15px;
padding:11px 13px}
input:focus{outline:2px solid var(--ct);border-color:var(--ct)}
button,.btn{display:inline-block;background:var(--ct);color:#04101d;border:0;
border-radius:8px;font-family:var(--sans);font-weight:720;font-size:15px;
padding:12px 16px;cursor:pointer;letter-spacing:.01em;text-align:center}
button.full{width:100%;margin-top:18px}
button:hover,.btn:hover{filter:brightness(1.08)}
button:disabled{opacity:.5}
.ghost{background:var(--surface2);color:var(--ink);border:1px solid var(--line);
font-weight:600}
.small{font-family:var(--mono);font-size:12px;color:var(--faint)}
.drop{border:1.5px dashed var(--line);border-radius:10px;padding:22px 16px;
text-align:center;cursor:pointer;background:var(--surface2);transition:.15s}
.drop:hover,.drop.over{border-color:var(--ct);background:#1d2532}
.drop .big{font-weight:640;margin:0 0 4px}
.drop .sm{font-family:var(--mono);font-size:12px;color:var(--muted);margin:0}
input[type=file]{display:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));
gap:14px;margin-top:6px}
.rcard{background:var(--surface);border:1px solid var(--line);border-radius:11px;
padding:16px 17px;display:flex;flex-direction:column;gap:9px}
.rcard:hover{border-color:var(--ct)}
.rtop{display:flex;align-items:baseline;gap:8px}
.rmap{font-weight:700;font-size:16px;text-transform:capitalize}
.rdate{font-family:var(--mono);font-size:11px;color:var(--faint);margin-left:auto}
.rstats{font-family:var(--mono);font-size:12px;color:var(--muted);
display:flex;gap:12px;flex-wrap:wrap}
.rstats b{color:var(--ink);font-variant-numeric:tabular-nums}
.rsum{font-size:13.5px;color:#cdd5e0;
display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.rrow{display:flex;gap:8px;margin-top:2px}
.rrow a,.rrow button{font-size:12.5px;padding:7px 12px}
.del{background:transparent;color:var(--crit);border:1px solid var(--line)}
.empty{text-align:center;color:var(--muted);padding:34px 10px;
font-family:var(--mono);font-size:13px}
.progcard{margin-bottom:26px}
.proggrid{display:flex;gap:24px;flex-wrap:wrap;align-items:center}
.progradar{flex:1 1 300px;min-width:250px}
.progrows{flex:1 1 300px;min-width:250px;display:flex;flex-direction:column;gap:9px}
.progrow{display:flex;align-items:center;gap:12px;font-family:var(--mono);font-size:13px}
.pcat{width:92px;color:var(--muted)}
.pcur{width:26px;text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
.pdelta{width:46px;font-size:11px}
.pdelta.up{color:var(--good)}.pdelta.down{color:var(--crit)}.pdelta.flat{color:var(--faint)}
.reslegend{display:flex;gap:18px;justify-content:center;font-family:var(--mono);
font-size:11px;color:var(--muted);margin:8px 0 0}
.reslegend span{display:flex;align-items:center;gap:6px}
.rl-you::before{content:"";width:15px;height:3px;background:var(--ct)}
.rl-goal::before{content:"";width:15px;border-top:2px dashed var(--faint)}
.steps{display:flex;flex-direction:column;gap:11px;margin:22px 0 0}
.step{display:grid;grid-template-columns:auto 1fr;gap:12px;align-items:center;
font-family:var(--mono);font-size:13px;color:var(--faint)}
.step .dot{width:9px;height:9px;border-radius:50%;background:var(--line)}
.step.on{color:var(--ink)}.step.on .dot{background:var(--ct);box-shadow:0 0 9px var(--ct)}
.step.done{color:var(--muted)}.step.done .dot{background:var(--good)}
.bar{height:4px;background:var(--line);border-radius:3px;overflow:hidden;margin:22px 0 0}
.bar>i{display:block;height:100%;background:var(--ct);width:15%;transition:width .6s}
.pick{display:flex;flex-direction:column;gap:8px;margin-top:6px}
.pick button{background:var(--surface2);color:var(--ink);border:1px solid var(--line);
text-align:left;font-family:var(--mono);font-weight:600;width:100%}
.pick button:hover{border-color:var(--ct)}
.err{color:var(--crit);font-family:var(--mono);font-size:13px}
.foot{font-family:var(--mono);font-size:11px;color:var(--faint);margin-top:26px;
text-align:center}
.tabbar{display:flex;gap:10px;font-family:var(--mono);font-size:13px;margin:0 0 20px}
"""


# --- animated tactical backdrop: slowly panning grid + drifting radar glows ---
BGFX_CSS = """
body{background-image:none!important}
.bgfx{position:fixed;inset:0;z-index:-1;overflow:hidden;pointer-events:none;
background:var(--bg)}
.bgfx .grid{position:absolute;inset:-60px;
background-image:linear-gradient(var(--line) 1px,transparent 1px),
linear-gradient(90deg,var(--line) 1px,transparent 1px);
background-size:46px 46px;opacity:.55;animation:bgpan 14s linear infinite}
@keyframes bgpan{from{transform:translate(0,0)}to{transform:translate(46px,46px)}}
.bgfx .glow{position:absolute;border-radius:50%;filter:blur(70px);
will-change:transform}
.bgfx .g1{width:540px;height:540px;top:-140px;left:-90px;
background:radial-gradient(circle,rgba(90,169,240,.40),transparent 70%);
animation:bgf1 26s ease-in-out infinite}
.bgfx .g2{width:480px;height:480px;bottom:-160px;right:-70px;
background:radial-gradient(circle,rgba(224,165,61,.26),transparent 70%);
animation:bgf2 32s ease-in-out infinite}
.bgfx .g3{width:420px;height:420px;top:38%;left:52%;
background:radial-gradient(circle,rgba(90,169,240,.22),transparent 70%);
animation:bgf3 38s ease-in-out infinite}
@keyframes bgf1{0%,100%{transform:translate(0,0)}50%{transform:translate(130px,90px)}}
@keyframes bgf2{0%,100%{transform:translate(0,0)}50%{transform:translate(-110px,-90px)}}
@keyframes bgf3{0%,100%{transform:translate(0,0) scale(1)}50%{transform:translate(-90px,60px) scale(1.18)}}
.bgfx .sweep{position:absolute;top:50%;left:50%;width:1500px;height:1500px;
border-radius:50%;transform:translate(-50%,-50%);opacity:.6;
background:conic-gradient(from 0deg,rgba(90,169,240,.13) 0deg,
rgba(90,169,240,.03) 26deg,transparent 60deg,transparent 360deg);
-webkit-mask:radial-gradient(circle,#000 8%,rgba(0,0,0,.35) 40%,transparent 64%);
mask:radial-gradient(circle,#000 8%,rgba(0,0,0,.35) 40%,transparent 64%);
animation:bgsweep 10s linear infinite}
@keyframes bgsweep{from{transform:translate(-50%,-50%) rotate(0)}
to{transform:translate(-50%,-50%) rotate(360deg)}}
.bgfx::after{content:"";position:absolute;inset:0;
background:radial-gradient(125% 90% at 50% -5%,transparent 42%,var(--bg) 100%)}
@media (prefers-reduced-motion:reduce){
.bgfx .grid,.bgfx .glow,.bgfx .sweep{animation:none}}
"""

BGFX_HTML = ('<div class="bgfx"><div class="grid"></div>'
             '<div class="sweep"></div>'
             '<div class="glow g1"></div><div class="glow g2"></div>'
             '<div class="glow g3"></div></div>')

# --- CS2 tactical skin: buy-menu buttons, HUD brackets, muzzle-flash click ---
CS2_SKIN = """
button,.btn{font-family:var(--mono);text-transform:uppercase;letter-spacing:.09em;
font-weight:700;font-size:13.5px;border-radius:3px;
clip-path:polygon(0 0,calc(100% - 9px) 0,100% 9px,100% 100%,9px 100%,0 calc(100% - 9px));
box-shadow:inset 0 0 0 1px rgba(255,255,255,.14);
transition:filter .1s,transform .04s}
button:active,.btn:active{transform:translateY(1px)}
.ghost,button.ghost{box-shadow:inset 0 0 0 1px var(--line)}
.card{position:relative}
.card::before,.card::after{content:"";position:absolute;width:13px;height:13px;
border:2px solid var(--ct);opacity:.4;pointer-events:none}
.card::before{top:-1px;left:-1px;border-right:0;border-bottom:0}
.card::after{bottom:-1px;right:-1px;border-left:0;border-top:0}
.drop{font-family:var(--mono)}
.drop .big{text-transform:uppercase;letter-spacing:.05em}
.snd{font-size:11px!important;padding:8px 11px!important;letter-spacing:.12em}
@keyframes muzz{0%{filter:brightness(1.7) saturate(1.2)}100%{filter:brightness(1)}}
.fired{animation:muzz .16s ease-out}
"""

# in-browser weapon SFX (Web Audio, synthesized — no copyrighted audio) + a
# muzzle-flash flick on click. Mute is remembered per browser.
SFX_JS = """<script>
(function(){
 var KEY='cs2sfx', on=true;
 try{on=localStorage.getItem(KEY)!=='0';}catch(e){}
 var ac=null;
 function ctx(){try{if(!ac)ac=new (window.AudioContext||window.webkitAudioContext)();
   if(ac.state==='suspended')ac.resume();}catch(e){}return ac;}
 function noise(c,t,dur,type,f1,f2,q,vol){
   var b=c.createBuffer(1,Math.max(1,c.sampleRate*dur),c.sampleRate),d=b.getChannelData(0);
   for(var i=0;i<d.length;i++){var e=i/d.length;d[i]=(Math.random()*2-1)*Math.pow(1-e,1.4);}
   var n=c.createBufferSource();n.buffer=b;
   var bp=c.createBiquadFilter();bp.type=type;bp.frequency.setValueAtTime(f1,t);
   if(f2)bp.frequency.linearRampToValueAtTime(f2,t+dur);bp.Q.value=q||1;
   var g=c.createGain();g.gain.value=vol;n.connect(bp);bp.connect(g);g.connect(c.destination);
   n.start(t);n.stop(t+dur);
 }
 function click(){if(!on)return;var c=ctx();if(!c)return;var t=c.currentTime;
   var o=c.createOscillator(),g=c.createGain();o.type='square';
   o.frequency.setValueAtTime(340,t);o.frequency.exponentialRampToValueAtTime(150,t+.05);
   g.gain.setValueAtTime(.05,t);g.gain.exponentialRampToValueAtTime(.0001,t+.07);
   o.connect(g);g.connect(c.destination);o.start(t);o.stop(t+.08);
   noise(c,t,.03,'highpass',1800,0,1,.045);
 }
 function rack(){if(!on)return;var c=ctx();if(!c)return;var t=c.currentTime;
   noise(c,t,.16,'bandpass',700,2600,1.3,.08);
   var o=c.createOscillator(),g=c.createGain();o.type='sine';
   o.frequency.setValueAtTime(170,t+.10);o.frequency.exponentialRampToValueAtTime(55,t+.2);
   g.gain.setValueAtTime(.11,t+.10);g.gain.exponentialRampToValueAtTime(.0001,t+.22);
   o.connect(g);g.connect(c.destination);o.start(t+.10);o.stop(t+.23);
 }
 document.addEventListener('click',function(e){
   var el=e.target.closest('button,.btn,.drop,.rpplay,summary');
   if(!el)return;
   if(el.classList.contains('full')||el.getAttribute('type')==='submit'||
      /submit/i.test(el.className)) rack(); else click();
   var fx=el.closest('button,.btn,.drop,summary')||el;
   fx.classList.remove('fired');void fx.offsetWidth;fx.classList.add('fired');
 },true);
 var b=document.getElementById('sndtgl');
 function upd(){if(b)b.textContent=on?'SFX \\u25cf':'SFX \\u25cb';}
 if(b){upd();b.addEventListener('click',function(ev){ev.preventDefault();
   on=!on;try{localStorage.setItem(KEY,on?'1':'0');}catch(e){}if(on)click();upd();});}
})();
</script>"""


# crosshair mark — inherits currentColor (brand blue) in the nav
LOGO_MARK = (
    '<svg class=logo viewBox="0 0 32 32" fill="none" stroke="currentColor" '
    'xmlns="http://www.w3.org/2000/svg" aria-hidden="true">'
    '<circle cx="16" cy="16" r="12.5" stroke-width="2"/>'
    '<line x1="16" y1="2.5" x2="16" y2="10" stroke-width="2.6" stroke-linecap="round"/>'
    '<line x1="16" y1="22" x2="16" y2="29.5" stroke-width="2.6" stroke-linecap="round"/>'
    '<line x1="2.5" y1="16" x2="10" y2="16" stroke-width="2.6" stroke-linecap="round"/>'
    '<line x1="22" y1="16" x2="29.5" y2="16" stroke-width="2.6" stroke-linecap="round"/>'
    '<circle cx="16" cy="16" r="2.6" fill="currentColor" stroke="none"/></svg>')

# standalone favicon (dark tile + blue crosshair, reads at 16px)
FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#0b0e13"/>'
    '<g fill="none" stroke="#5aa9f0" stroke-linecap="round">'
    '<circle cx="16" cy="16" r="10.5" stroke-width="2"/>'
    '<line x1="16" y1="3.5" x2="16" y2="9" stroke-width="2.4"/>'
    '<line x1="16" y1="23" x2="16" y2="28.5" stroke-width="2.4"/>'
    '<line x1="3.5" y1="16" x2="9" y2="16" stroke-width="2.4"/>'
    '<line x1="23" y1="16" x2="28.5" y2="16" stroke-width="2.4"/></g>'
    '<circle cx="16" cy="16" r="2.6" fill="#5aa9f0"/></svg>')

FAVICON_LINK = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'

# social link previews (rich cards on Reddit / X / Discord / Facebook) + SEO
_DESC = ("Upload a CS2 demo and get an AI coach's breakdown of every death — "
         "the mistake, the map callout, the fix, and a 2D replay. "
         "Free, no account needed.")
META = (
    f'<meta name="description" content="{_DESC}">'
    '<meta property="og:title" content="AI CS2 Analyst — see why you died, round by round">'
    f'<meta property="og:description" content="{_DESC}">'
    '<meta property="og:image" content="https://cs2demoanalysis.com/og.png">'
    '<meta property="og:url" content="https://cs2demoanalysis.com/">'
    '<meta property="og:type" content="website">'
    '<meta property="og:site_name" content="AI CS2 Analyst">'
    '<meta name="twitter:card" content="summary_large_image">'
    '<meta name="twitter:title" content="AI CS2 Analyst — see why you died">'
    f'<meta name="twitter:description" content="{_DESC}">'
    '<meta name="twitter:image" content="https://cs2demoanalysis.com/og.png">')


def shell(request: Request, body: str, nav: bool = True) -> str:
    u = user(request)
    navbar = ""
    if nav:
        if u and u.get("is_guest"):
            right = ("<span class=who>Guest</span>"
                     "<a class=btn href=/signup>Save your reports</a>")
        elif u:
            right = (f"<span class=who>{esc(u['ign'] or u['email'])}</span>"
                     "<a class=btn ghost href=/logout>Log out</a>")
        else:
            right = ("<a href=/login>Log in</a> "
                     "<a class=btn href=/signup>Sign up</a>")
        navbar = (f"<div class=nav><a class=brand href=/>{LOGO_MARK}"
                  f"<span>AI CS2 Analyst</span></a>"
                  f"<span class=sp></span>"
                  f"<button id=sndtgl class='btn ghost snd' type=button>SFX</button>"
                  f"{right}</div>")
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>AI CS2 Analyst — CS2 demo coaching</title>{FAVICON_LINK}"
            f"{META}<style>{STYLE}{CS2_SKIN}{BGFX_CSS}</style></head><body>"
            f"{BGFX_HTML}{navbar}{body}{SFX_JS}</body></html>")


# ---------------------------------------------------------------- pipeline ---
def _run(job: dict, target: str, p=None):
    p = p if p is not None else core.load(job["path"])
    job["stage"] = "Analyzing your deaths"
    pack = context_pack.build_pack(job["path"], target, p=p)
    try:
        replays = replay.build_replays(p, target)
    except Exception:  # noqa: BLE001 — a replay glitch must never fail a report
        traceback.print_exc()
        replays = {}
    job["stage"] = "Writing your review"
    rep, meta = coach.generate(pack)
    html = report_html.render(pack, rep, meta, replays=replays)
    sb = pack["your_scoreboard"]
    store.save_report(job["id"], job["user_id"], {
        "map": pack["identity"]["map"], "player": target,
        "kd": sb["kd_ratio"], "adr": sb["adr"], "hs": sb["headshot_pct"],
        "rounds": pack["identity"]["rounds_played"], "deaths": sb["deaths"],
        "summary": rep["summary"], "skills": pack.get("skills")}, html)
    job["player"] = target
    job["status"] = "done"
    job["stage"] = "Complete"


def process(job_id: str):
    job = JOBS[job_id]
    try:
        job["status"] = "running"
        job["stage"] = "Reading the demo"
        p = core.load(job["path"])
        job["stage"] = "Verifying the scoreboard"
        players = core.scoreboard(p)["player"].tolist()
        job["players"] = players
        name = (job.get("name") or "").strip().lower()
        match = [pl for pl in players if pl.lower() == name]
        if not match:
            job["_parser"] = p
            job["status"] = "pick"
            job["stage"] = "Pick your player"
            return
        _run(job, match[0], p=p)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        job["status"] = "error"
        job["error"] = str(e)


def _guarded(job, player, p):
    try:
        _run(job, player, p=p)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        job["status"] = "error"
        job["error"] = str(e)


# ------------------------------------------------------------ faceit sync ---
SYNCS: dict[int, dict] = {}  # uid -> live progress for the dashboard


def faceit_sync(uid: int, max_new: int = 3):
    """Pull the user's newest FACEIT matches and analyze the unseen ones.
    Caps at max_new per run to bound Claude spend; records every match id
    (even skips/failures) so a match is never pulled — or paid for — twice."""
    st = SYNCS[uid] = {"status": "running", "msg": "Fetching your matches…",
                       "done": 0, "total": 0, "new": 0}
    try:
        u = store.user_by_id(uid)
        pid = u.get("faceit_player_id")
        if not pid:
            st.update(status="error", msg="No FACEIT account connected.")
            return
        target = (u.get("faceit_nickname") or u.get("ign") or "").strip()
        seen = store.synced_match_ids(uid)
        fresh = [m for m in faceit.recent_matches(pid, limit=10)
                 if m["match_id"] not in seen][:max_new]
        st["total"] = len(fresh)
        if not fresh:
            st.update(status="done",
                      msg="You're already up to date — no new matches.")
            return
        for m in fresh:
            mid = m["match_id"]
            st["msg"] = f"Analyzing match {st['done'] + 1} of {len(fresh)}…"
            dest = UPLOAD / f"fc_{mid[:12]}.dem"
            try:
                url = faceit.demo_url(mid)
                if not url:
                    store.mark_faceit_match(uid, mid, None, "no-demo")
                    st["done"] += 1
                    continue
                faceit.download_demo(url, dest)
                p = core.load(str(dest))
                players = core.scoreboard(p)["player"].tolist()
                match = [pl for pl in players if pl.lower() == target.lower()]
                if not match:
                    store.mark_faceit_match(uid, mid, None, "no-match")
                    st["done"] += 1
                    continue
                job = {"id": uuid.uuid4().hex[:12], "path": str(dest),
                       "user_id": uid}
                _run(job, match[0], p=p)
                store.mark_faceit_match(uid, mid, job["id"], "done")
                st["new"] += 1
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                store.mark_faceit_match(uid, mid, None, "error")
            finally:
                dest.unlink(missing_ok=True)
                dest.with_name(dest.stem + "_raw.dem").unlink(missing_ok=True)
                st["done"] += 1
        st.update(status="done",
                  msg=f"Synced {st['new']} new match(es) from FACEIT.")
    except faceit.FaceitError as e:
        st.update(status="error", msg=str(e))
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        st.update(status="error", msg=str(e))


# --------------------------------------------------------------------- auth ---
@app.get("/signup", response_class=HTMLResponse)
def signup_form(request: Request, err: str = ""):
    u = user(request)
    if u and not u.get("is_guest"):
        return RedirectResponse("/", 303)
    e = f"<p class=err>{esc(err)}</p>" if err else ""
    guest_note = ("<p class=small style='margin:0 0 12px;color:var(--good)'>"
                  "Your guest reports will move to this account.</p>"
                  if u and u.get("is_guest") else "")
    return shell(request,
        "<div class='wrap narrow'><p class=eyebrow>Create account</p>"
        "<h1>Start your <span class=hl>demo log</span></h1>" + guest_note +
        "<div class=card>" + _social_buttons() +
        "<form method=post action=/signup>" + e +
        "<label>Email</label><input name=email type=email required>"
        "<label>Password</label><input name=password type=password required minlength=6>"
        "<label>Your CS2 in-game name</label>"
        "<input name=ign placeholder='the name you play under' required>"
        "<p class=small>So we auto-find you in every demo you upload.</p>"
        "<button class=full type=submit>Create account</button></form></div>"
        + ("" if u else '<a class="btn ghost full" href="/guest" '
           'style="margin-top:14px">Try it as a guest — no account</a>')
        + "<p class=foot>Already have one? <a href=/login>Log in</a></p></div>")


@app.post("/signup")
def signup(request: Request, email: str = Form(...), password: str = Form(...),
           ign: str = Form(...)):
    cur = user(request)
    if cur and cur.get("is_guest"):
        # promote the guest row in place so its reports carry over
        if store.promote_guest(cur["id"], email, password, ign):
            return RedirectResponse("/", 303)
        return RedirectResponse(
            "/signup?err=That+email+is+already+registered", 303)
    if not store.user_by_email(email):
        uid = store.create_user(email, password, ign)
        if uid:
            request.session["uid"] = uid
            return RedirectResponse("/", 303)
    return RedirectResponse("/signup?err=That+email+is+already+registered", 303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, err: str = ""):
    u = user(request)
    if u and not u.get("is_guest"):
        return RedirectResponse("/", 303)
    e = f"<p class=err>{esc(err)}</p>" if err else ""
    return shell(request,
        "<div class='wrap narrow'><p class=eyebrow>Welcome back</p>"
        "<h1>Log in</h1><div class=card>" + _social_buttons() +
        "<form method=post action=/login>" + e +
        "<label>Email</label><input name=email type=email required>"
        "<label>Password</label><input name=password type=password required>"
        "<button class=full type=submit>Log in</button></form></div>"
        + ("" if u else '<a class="btn ghost full" href="/guest" '
           'style="margin-top:14px">Try it as a guest — no account</a>')
        + "<p class=foot>New here? <a href=/signup>Create an account</a></p></div>")


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    u = store.user_by_email(email)
    if u and store.verify_pw(password, u["pw"]):
        request.session["uid"] = u["id"]
        return RedirectResponse("/", 303)
    return RedirectResponse("/login?err=Wrong+email+or+password", 303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", 303)


@app.get("/guest")
def continue_as_guest(request: Request):
    # start a guest session (if nobody yet), then land on the uploader dashboard
    if not user(request):
        request.session["uid"] = store.create_guest_user()
    return RedirectResponse("/", 303)


@app.get("/auth/google")
async def google_login(request: Request):
    if not GOOGLE_ENABLED:
        return RedirectResponse("/login", 303)
    redirect_uri = f"https://{OUR_HOST}/auth/google/callback"
    return await oauth.google.authorize_redirect(request, redirect_uri)


@app.get("/auth/google/callback")
async def google_callback(request: Request):
    if not GOOGLE_ENABLED:
        return RedirectResponse("/login", 303)
    try:
        token = await oauth.google.authorize_access_token(request)
    except Exception:  # noqa: BLE001 — user denied, state expired, etc.
        return RedirectResponse("/login?err=Google+sign-in+was+cancelled", 303)
    info = token.get("userinfo") or {}
    email = (info.get("email") or "").lower().strip()
    if not email or info.get("email_verified") is False:
        return RedirectResponse(
            "/login?err=Your+Google+account+has+no+verified+email", 303)
    name = info.get("name") or info.get("given_name") or ""
    uid = store.upsert_google_user(email, name, info.get("sub") or "")
    request.session["uid"] = uid
    return RedirectResponse("/", 303)


# --- Steam OpenID 2.0 (keyless; STEAM_API_KEY only enriches the name) ---
_STEAM_LOGIN = "https://steamcommunity.com/openid/login"
_STEAM_ID_RE = re.compile(r"https://steamcommunity\.com/openid/id/(\d+)")


@app.get("/auth/steam")
def steam_login(request: Request):
    if not STEAM_ENABLED:
        return RedirectResponse("/login", 303)
    params = {
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.mode": "checkid_setup",
        "openid.return_to": f"https://{OUR_HOST}/auth/steam/callback",
        "openid.realm": f"https://{OUR_HOST}",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
    }
    return RedirectResponse(_STEAM_LOGIN + "?" + urllib.parse.urlencode(params),
                            303)


@app.get("/auth/steam/callback")
async def steam_callback(request: Request):
    if not STEAM_ENABLED:
        return RedirectResponse("/login", 303)
    import httpx
    # verify the assertion by echoing it back to Steam with check_authentication
    data = dict(request.query_params)
    data["openid.mode"] = "check_authentication"
    claimed = request.query_params.get("openid.claimed_id", "")
    m = _STEAM_ID_RE.match(claimed)
    if not m:
        return RedirectResponse("/login?err=Steam+sign-in+failed", 303)
    steam_id = m.group(1)
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(_STEAM_LOGIN, data=data)
            if "is_valid:true" not in r.text:
                return RedirectResponse("/login?err=Steam+could+not+verify", 303)
            name = ""
            key = os.getenv("STEAM_API_KEY", "")
            if key:
                pr = await c.get(
                    "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v2/",
                    params={"key": key, "steamids": steam_id})
                players = pr.json().get("response", {}).get("players", [])
                if players:
                    name = players[0].get("personaname", "")
            if not name:
                # public profile XML — persona name without any API key
                try:
                    xr = await c.get(
                        f"https://steamcommunity.com/profiles/{steam_id}?xml=1")
                    mm = re.search(
                        r"<steamID><!\[CDATA\[(.*?)\]\]></steamID>", xr.text)
                    if mm:
                        name = mm.group(1).strip()
                except Exception:  # noqa: BLE001
                    pass
    except Exception:  # noqa: BLE001
        return RedirectResponse("/login?err=Steam+sign-in+failed", 303)
    uid = store.upsert_steam_user(steam_id, name)
    request.session["uid"] = uid
    return RedirectResponse("/", 303)


# ---------------------------------------------------------------- dashboard ---
def _faceit_card(u: dict) -> str:
    if not faceit.enabled():
        return ""
    nick = u.get("faceit_nickname")
    st = SYNCS.get(u["id"])
    banner = ""
    if st:
        cls = "err" if st["status"] == "error" else "small"
        prog = (f" ({st['done']}/{st['total']})"
                if st["status"] == "running" and st["total"] else "")
        banner = f"<p class={cls} style='margin:10px 0 0'>{esc(st['msg'])}{prog}</p>"
    if nick:
        return (
            "<div class=card style='margin-bottom:26px'>"
            "<p class=h style='margin:0 0 4px'>FACEIT connected</p>"
            f"<p class=small style='margin:0'>Pulling matches for "
            f"<b style='color:var(--ink)'>{esc(nick)}</b> · "
            "up to 3 newest per sync</p>"
            "<div class=rrow style='margin-top:14px'>"
            "<form method=post action=/sync/faceit>"
            "<button type=submit>Sync new matches</button></form>"
            "<form method=post action=/disconnect/faceit>"
            "<button class='ghost' type=submit>Disconnect</button></form>"
            f"</div>{banner}</div>")
    return (
        "<div class=card style='margin-bottom:26px'>"
        "<p class=h style='margin:0 0 4px'>Connect FACEIT</p>"
        "<p class=small style='margin:0'>Auto-pull your recent FACEIT "
        "matches — no manual demo downloads.</p>"
        "<form method=post action=/connect/faceit style='margin-top:12px;"
        "display:flex;gap:10px;flex-wrap:wrap'>"
        "<input name=nickname placeholder='your FACEIT nickname' required "
        "style='flex:1;min-width:200px'>"
        "<button type=submit>Connect</button></form>"
        f"{banner}</div>")


_LANDING_CSS = """<style>
.hero{text-align:center;padding:14px 0 6px}
.hero .eyebrow{justify-content:center;display:flex}
.hero h1{font-size:clamp(30px,6vw,54px)}
.hero .lede{margin:16px auto 0;max-width:600px}
.cta-row{display:flex;gap:12px;justify-content:center;flex-wrap:wrap;margin:24px 0 0}
.cta-row .btn{min-width:150px}
.sec{margin:58px 0 0}
.sec-h{font-family:var(--mono);font-size:12px;letter-spacing:.24em;
text-transform:uppercase;color:var(--ct);text-align:center;margin:0 0 8px}
.sec-t{font-size:clamp(22px,4vw,32px);font-weight:760;text-align:center;
letter-spacing:-.02em;margin:0 0 24px;text-wrap:balance}
.steps3{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
@media(max-width:640px){.steps3{grid-template-columns:1fr}}
.step3{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:22px}
.step3 .n{font-family:var(--mono);color:var(--ct);font-size:13px;letter-spacing:.2em}
.step3 h3{margin:9px 0 6px;font-size:18px}
.step3 p{margin:0;color:var(--muted);font-size:14.5px}
.ladder{display:flex;align-items:flex-end;gap:7px;justify-content:center;
height:150px;max-width:520px;margin:0 auto}
.lv{flex:1;display:flex;flex-direction:column;align-items:center;
justify-content:flex-end;gap:7px}
.lv .bar{width:100%;border-radius:4px 4px 0 0;box-shadow:0 0 12px -4px currentColor}
.lv .num{font-family:var(--mono);font-size:11px;color:var(--faint)}
.lv.top .num{color:var(--crit);font-weight:700}
.twocol{display:grid;grid-template-columns:1fr 1fr;gap:18px;align-items:stretch}
@media(max-width:720px){.twocol{grid-template-columns:1fr}}
.kfx{display:flex;align-items:center;justify-content:flex-end;gap:11px;
background:rgba(0,0,0,.34);border:1px solid var(--line);border-radius:7px;
padding:8px 13px;margin:0 0 13px;font-family:var(--mono);font-size:13px;
font-weight:700;letter-spacing:.03em;text-transform:uppercase}
.mline{display:grid;grid-template-columns:auto 1fr;gap:10px;margin:0 0 8px}
.mline .tg{font-family:var(--mono);font-size:10px;letter-spacing:.16em;
text-transform:uppercase;padding-top:2px}
</style>"""


def _landing_body() -> str:
    radar = report_html.radar_svg({
        "Aim": 61, "Fragging": 76, "Trading": 40, "Entry": 30,
        "Utility": 47, "Positioning": 54})
    rifle = ('<svg width="52" height="16" viewBox="0 0 64 20" fill="currentColor" '
             'style="display:block">' + report_html._WICONS["rifle"] + '</svg>')
    lv_colors = ["#8a97a8", "#8a97a8", "#4a9e5a", "#4a9e5a", "#e0c33d",
                 "#e0c33d", "#e0a53d", "#e08a3d", "#e5643d", "#e5484d"]
    ladder = "".join(
        f'<div class="lv{" top" if i == 9 else ""}">'
        f'<div class="bar" style="height:{30 + i * 11}px;background:{lv_colors[i]};'
        f'color:{lv_colors[i]}"></div><div class="num">{i + 1}</div></div>'
        for i in range(10))
    sample = (
        '<div class="kfx"><span style="color:var(--ct)">M1KE_ON</span>'
        '<span style="display:inline-flex;align-items:center;gap:6px;'
        f'color:var(--ink)">{rifle}<span style="width:9px;height:9px;'
        'border-radius:50%;background:var(--crit);box-shadow:0 0 7px var(--crit)">'
        '</span></span><span style="color:var(--t);border:1.5px solid var(--t);'
        'border-radius:4px;padding:2px 9px">YOU</span></div>'
        '<p style="margin:0 0 12px;color:#cdd5e0;font-size:14.5px">You lost the '
        'opening duel at Underpass to an M4 for 0 damage.</p>'
        '<div class="mline"><span class="tg" style="color:var(--crit)">Mistake'
        '</span><p style="margin:0;font-size:14px">You dry-entered — a flash and '
        'HE were still in your bag.</p></div>'
        '<div class="mline"><span class="tg" style="color:var(--good)">Fix</span>'
        '<p style="margin:0;font-size:14px;color:#cdd5e0">Pop the flash before you '
        'swing. Never take the opener dry.</p></div>')
    return (
        _LANDING_CSS +
        "<div class=wrap>"
        # hero
        "<div class=hero><p class=eyebrow>AI CS2 Demo Coach</p>"
        "<h1>Stop reading stats.<br>See <span class=hl>why you died</span>, "
        "round by round.</h1>"
        "<p class=lede>Upload a CS2 demo and an AI coach breaks down every death "
        "— the mistake, the map callout, the fix, and a replay of exactly where "
        "it happened. Don't spend an hour rewatching; we do it in a minute.</p>"
        "<div class=cta-row>"
        "<a class=btn href=/signup>Sign up — free</a>"
        "<a class='btn ghost' href=/login>Log in</a>"
        "<a class='btn ghost' href=/guest>Continue as guest</a></div>"
        "<p class=small style='margin-top:12px'>No account needed to try it.</p>"
        "</div>"
        # the climb — FACEIT ladder
        "<div class=sec><p class=sec-h>The climb</p>"
        "<p class=sec-t>Fix your leaks. Reach Level 10.</p>"
        "<div class=card>"
        f"<div class=ladder>{ladder}</div>"
        "<p class=small style='text-align:center;margin:18px 0 0;color:var(--muted)'>"
        "Every match becomes a lesson — patch the mistakes that keep you stuck and "
        "climb from wherever you are to <b style='color:var(--crit)'>FACEIT Level "
        "10</b>.</p></div></div>"
        # how it works
        "<div class=sec><p class=sec-h>How it works</p>"
        "<p class=sec-t>Three steps to your first debrief.</p>"
        "<div class=steps3>"
        "<div class=step3><div class=n>01</div><h3>Upload your demo</h3>"
        "<p>Drag in a .dem, or connect Steam / FACEIT. Compressed FACEIT demos "
        "work too — we extract them.</p></div>"
        "<div class=step3><div class=n>02</div><h3>AI reviews every death</h3>"
        "<p>The mistake, the callout, and a fix for each — plus a 2D replay of "
        "where it happened.</p></div>"
        "<div class=step3><div class=n>03</div><h3>Track your skills &amp; climb"
        "</h3><p>Aim, positioning, utility, trading and more — scored every match "
        "so you can see progress.</p></div></div></div>"
        # examples
        "<div class=sec><p class=sec-h>What you get</p>"
        "<p class=sec-t>A coach's read of every round.</p>"
        "<div class=twocol>"
        f"<div class=card>{sample}</div>"
        f"<div class=card style='text-align:center'>{radar}"
        "<p class=small style='margin-top:4px;color:var(--muted)'>Your skill "
        "profile vs a Level-10 goal</p></div></div></div>"
        # final CTA
        "<div class=sec style='text-align:center'>"
        "<p class=sec-t style='margin-bottom:18px'>Ready to see why you keep "
        "losing?</p><div class=cta-row>"
        "<a class=btn href=/signup>Sign up — free</a>"
        "<a class='btn ghost' href=/guest>Continue as guest</a></div>"
        "<p class=small style='text-align:center;margin-top:40px;color:var(--faint)'>"
        "cs2demoanalysis.com · every death, diagnosed</p></div>"
        "</div>")


@app.get("/", response_class=HTMLResponse)
def home(request: Request, msg: str = "", err: str = ""):
    u = user(request)
    if not u:
        return shell(request, _landing_body())

    guest = bool(u.get("is_guest"))
    reports = store.list_reports(u["id"])
    if reports:
        cards = "".join(_report_card(r) for r in reports)
        history = f"<div class=grid>{cards}</div>"
    else:
        history = ("<div class=empty>No matches yet — upload your first demo "
                   "above to start your log.</div>")
    banner = ""
    if err:
        banner = f"<p class=err style='margin:0 0 18px'>{esc(err)}</p>"
    elif msg:
        banner = f"<p class=small style='margin:0 0 18px'>{esc(msg)}</p>"
    guest_banner = ""
    if guest:
        guest_banner = (
            "<div class=card style='margin:0 0 20px;border-color:"
            "rgba(63,185,80,.4);background:rgba(63,185,80,.06)'>"
            "<p style='margin:0'><b>You're browsing as a guest.</b> "
            "<a href=/signup>Sign up free</a> to keep these reports, track your "
            "progress, and connect Steam/FACEIT — your current reports move with "
            "you.</p></div>")
    eyebrow = ("Guest session" if guest
               else f"Welcome, {esc(u['ign'] or u['email'])}")
    extras = "" if guest else (_faceit_card(u) + _progression(reports))
    return shell(request,
        "<div class=wrap>"
        f"<p class=eyebrow>{eyebrow}</p>"
        "<h1>Your matches</h1>" + banner + guest_banner +
        "<div class=card style='margin-bottom:26px'>"
        "<form id=f method=post action=/analyze enctype=multipart/form-data>"
        "<div class=drop id=drop><p class=big id=fname>Drop a demo to analyze</p>"
        "<p class=sm>.dem, .zst, .gz or .bz2 &middot; compressed is fine, we extract it</p>"
        "</div>"
        "<input type=file id=file name=file accept='.dem,.zst,.gz,.bz2' required>"
        "<button class=full id=go type=submit>Analyze new match</button>"
        "</form></div>" + extras + history
        + "</div>" + _UPLOAD_JS)


def _report_card(r: dict) -> str:
    when = time.strftime("%b %d", time.localtime(r["created_at"]))
    mp = (r["map"] or "").replace("de_", "").replace("_", " ")
    return (
        f"<div class=rcard><div class=rtop>"
        f"<span class=rmap>{esc(mp)}</span>"
        f"<span class=rdate>{esc(when)}</span></div>"
        f"<div class=rstats><span>K/D <b>{esc(r['kd'])}</b></span>"
        f"<span>ADR <b>{esc(r['adr'])}</b></span>"
        f"<span>HS <b>{esc(r['hs'])}%</b></span>"
        f"<span><b>{esc(r['rounds'])}</b> rds</span></div>"
        f"<div class=rsum>{esc(r['summary'])}</div>"
        f"<div class=rrow><a class='btn' href=/report/{esc(r['id'])}>View review</a>"
        f"<form method=post action=/delete/{esc(r['id'])} "
        f"onsubmit=\"return confirm('Delete this report?')\">"
        f"<button class=del type=submit>Delete</button></form></div></div>")


def _spark(vals: list[int], w: int = 90, h: int = 22) -> str:
    n = len(vals)
    if n == 1:
        vals = vals * 2
        n = 2
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1

    def X(i):
        return 2 + i / (n - 1) * (w - 4)

    def Y(v):
        return 2 + (1 - (v - lo) / rng) * (h - 4)

    pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(vals))
    return (f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'style="flex:0 0 auto"><polyline points="{pts}" fill="none" '
            f'stroke="var(--ct)" stroke-width="1.5" stroke-linejoin="round"/>'
            f'<circle cx="{X(n - 1):.1f}" cy="{Y(vals[-1]):.1f}" r="2.2" '
            f'fill="var(--ct)"/></svg>')


def _progression(reports: list[dict]) -> str:
    with_sk = [r for r in reports if r.get("skills")]
    if not with_sk:
        return ""
    latest = with_sk[0]["skills"]
    radar = (report_html.radar_svg(latest)
             if all(c in latest for c in skillmod.CATEGORIES) else "")
    rows = ""
    for cat in skillmod.CATEGORIES:
        series = [r["skills"].get(cat) for r in reversed(with_sk)
                  if r["skills"].get(cat) is not None]
        if not series:
            continue
        cur, delta = series[-1], series[-1] - series[0]
        cls, ar = (("up", "▲") if delta > 2 else
                   ("down", "▼") if delta < -2 else ("flat", "→"))
        rows += (f'<div class=progrow><span class=pcat>{esc(cat)}</span>'
                 f'{_spark(series)}<span class=pcur>{cur}</span>'
                 f'<span class="pdelta {cls}">{ar} {abs(delta)}</span></div>')
    left = f'<div class=progradar>{radar}</div>' if radar else ""
    return (
        '<div class="card progcard"><p class=h style="margin-bottom:14px">'
        f'Your progression <span class=small>· {len(with_sk)} '
        f'{"match" if len(with_sk) == 1 else "matches"}</span></p>'
        f'<div class=proggrid>{left}<div class=progrows>{rows}</div></div>'
        '<p class=reslegend><span class=rl-you>Latest</span>'
        '<span class=rl-goal>Goal</span></p></div>')


_UPLOAD_JS = """<script>
const drop=document.getElementById('drop'),file=document.getElementById('file'),
fn=document.getElementById('fname'),f=document.getElementById('f'),
go=document.getElementById('go');
if(drop){drop.onclick=()=>file.click();
file.onchange=()=>{if(file.files[0])fn.textContent=file.files[0].name};
['dragover','dragenter'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.add('over')}));
['dragleave','drop'].forEach(e=>drop.addEventListener(e,ev=>{ev.preventDefault();drop.classList.remove('over')}));
drop.addEventListener('drop',ev=>{if(ev.dataTransfer.files[0]){file.files=ev.dataTransfer.files;fn.textContent=file.files[0].name}});
f.addEventListener('submit',()=>{go.disabled=true;go.textContent='Uploading…'});}
</script>"""


@app.post("/analyze")
async def analyze(request: Request, file: UploadFile, name: str = Form("")):
    u = user(request)
    if not u:
        # no account needed — spin up a guest session, reports save under it
        request.session["uid"] = store.create_guest_user()
        u = user(request)
    job_id = uuid.uuid4().hex[:12]
    dest = UPLOAD / f"{job_id}.dem"
    with open(dest, "wb") as out:
        while chunk := await file.read(1 << 20):
            out.write(chunk)
    JOBS[job_id] = {"id": job_id, "status": "queued", "stage": "Queued",
                    "name": name or u["ign"], "path": str(dest),
                    "user_id": u["id"]}
    POOL.submit(process, job_id)
    return RedirectResponse(f"/j/{job_id}", 303)


@app.post("/connect/faceit")
def connect_faceit(request: Request, nickname: str = Form(...)):
    u = user(request)
    if not u:
        return RedirectResponse("/login", 303)
    try:
        pl = faceit.find_player(nickname.strip())
    except faceit.FaceitError as e:
        return RedirectResponse(
            f"/?err={urllib.parse.quote(str(e))}", 303)
    store.set_faceit(u["id"], pl["nickname"], pl["player_id"])
    return RedirectResponse(
        f"/?msg={urllib.parse.quote('FACEIT connected as ' + pl['nickname'])}",
        303)


@app.post("/disconnect/faceit")
def disconnect_faceit(request: Request):
    u = user(request)
    if u:
        store.clear_faceit(u["id"])
    return RedirectResponse("/", 303)


@app.post("/sync/faceit")
def sync_faceit(request: Request):
    u = user(request)
    if not u:
        return RedirectResponse("/login", 303)
    if not u.get("faceit_player_id"):
        return RedirectResponse("/?err=Connect+a+FACEIT+account+first", 303)
    if SYNCS.get(u["id"], {}).get("status") != "running":
        POOL.submit(faceit_sync, u["id"])
    return RedirectResponse(
        "/?msg=" + urllib.parse.quote(
            "Syncing your FACEIT matches — refresh in a minute."), 303)


@app.post("/pick/{job_id}")
def pick(request: Request, job_id: str, player: str = Form(...)):
    u = user(request)
    job = JOBS.get(job_id)
    if not (u and job and job.get("user_id") == u["id"]):
        return RedirectResponse("/", 303)
    job["status"] = "running"
    job["stage"] = "Analyzing your deaths"
    p = job.pop("_parser", None)
    POOL.submit(lambda: _guarded(job, player, p))
    return RedirectResponse(f"/j/{job_id}", 303)


@app.get("/og.png")
def og_png():
    f = Path(__file__).parents[2] / "static" / "og.png"
    if not f.exists():
        return Response(status_code=404)
    return FileResponse(str(f), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/robots.txt")
def robots_txt():
    return Response(
        "User-agent: *\nAllow: /\n"
        "Sitemap: https://cs2demoanalysis.com/sitemap.xml\n",
        media_type="text/plain")


@app.get("/sitemap.xml")
def sitemap_xml():
    urls = ["", "signup", "login"]
    body = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<url><loc>https://{OUR_HOST}/{u}</loc></url>"
                      for u in urls) + "</urlset>")
    return Response(body, media_type="application/xml")


@app.get("/radar/{name}.png")
def radar_png(name: str):
    safe = re.sub(r"[^a-z0-9_]", "", name.lower())
    f = _RADAR_IMG / f"{safe}.png"
    if not f.exists():
        return Response(status_code=404)
    return FileResponse(str(f), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=604800"})


@app.get("/favicon.svg")
def favicon_svg():
    return Response(FAVICON_SVG, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/favicon.ico")
def favicon_ico():
    # browsers that ignore the <link> and probe /favicon.ico still get the mark
    return Response(FAVICON_SVG, media_type="image/svg+xml")


def _bars(days: list[str], vals: list[int], w: int = 640, h: int = 150) -> str:
    hi = max(vals) or 1
    n = len(vals)
    bw = w / n
    bars = ""
    for i, (d, v) in enumerate(zip(days, vals)):
        bh = (v / hi) * (h - 34)
        x = i * bw + bw * 0.16
        bwi = bw * 0.68
        y = h - 22 - bh
        lab = d[5:]  # MM-DD
        bars += (
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bwi:.1f}" height="{bh:.1f}" '
            f'rx="3" fill="var(--ct)" opacity="0.85"><title>{esc(d)}: {v}'
            f'</title></rect>'
            f'<text x="{x + bwi / 2:.1f}" y="{y - 5:.1f}" text-anchor="middle" '
            f'font-family="var(--mono)" font-size="10" fill="var(--muted)">'
            f'{v if v else ""}</text>'
            f'<text x="{x + bwi / 2:.1f}" y="{h - 6:.1f}" text-anchor="middle" '
            f'font-family="var(--mono)" font-size="9" fill="var(--faint)">{lab}'
            f'</text>')
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" '
            f'style="max-width:{w}px">{bars}</svg>')


@app.get("/stats", response_class=HTMLResponse)
def stats_dashboard(request: Request):
    if not is_admin(request):
        if not user(request):
            return RedirectResponse("/login", 303)
        return shell(request, "<div class='wrap narrow'><h1>Not found</h1>"
                     "<p class=small>This page is admin-only.</p></div>")

    s = store.traffic_stats()
    today = datetime.datetime.utcnow().strftime("%Y-%m-%d")
    days = [(datetime.datetime.utcnow() - datetime.timedelta(days=k))
            .strftime("%Y-%m-%d") for k in range(13, -1, -1)]
    views = [s["by_day"].get(d, {}).get("v", 0) for d in days]
    visitors = [s["by_day"].get(d, {}).get("u", 0) for d in days]
    signups_14 = sum(s["signups_by_day"].get(d, 0) for d in days)
    tv = s["by_day"].get(today, {})

    def tile(label, value, sub=""):
        subhtml = f"<div class=small style='margin-top:4px'>{esc(sub)}</div>" if sub else ""
        return (f"<div class=card style='padding:18px 20px'>"
                f"<div class=small style='letter-spacing:.14em;text-transform:uppercase'>{esc(label)}</div>"
                f"<div style='font-size:34px;font-weight:760;font-variant-numeric:tabular-nums;margin-top:6px'>{esc(value)}</div>"
                f"{subhtml}</div>")

    tiles = ("<div class=grid style='grid-template-columns:repeat(auto-fill,minmax(190px,1fr))'>"
             + tile("Visitors (all-time)", s["total_visitors"], f"{s['total_views']} pageviews")
             + tile("Today", tv.get("u", 0), f"{tv.get('v', 0)} views")
             + tile("Signups (14d)", signups_14, f"{s['users_total']} total")
             + tile("Reports made", s["reports_total"])
             + "</div>")

    refs = "".join(
        f"<tr><td style='padding:7px 10px'>{esc(r)}</td>"
        f"<td style='padding:7px 10px;text-align:right;font-variant-numeric:tabular-nums'>{u}</td>"
        f"<td style='padding:7px 10px;text-align:right;color:var(--faint);font-variant-numeric:tabular-nums'>{v}</td></tr>"
        for r, v, u in s["top_referrers"]) or "<tr><td class=small style='padding:10px'>No visits yet</td></tr>"
    paths = "".join(
        f"<tr><td style='padding:7px 10px'>{esc(p)}</td>"
        f"<td style='padding:7px 10px;text-align:right;font-variant-numeric:tabular-nums'>{v}</td></tr>"
        for p, v, u in s["top_paths"]) or "<tr><td class=small style='padding:10px'>—</td></tr>"

    thead = "font-family:var(--mono);font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted);text-align:left;padding:7px 10px"
    body = (
        "<div class=wrap>"
        "<p class=eyebrow>Analytics</p><h1>Traffic</h1>"
        "<p class=lede>Anonymous, cookie-free. Add <span style='font-family:var(--mono);color:var(--ct)'>?ref=reddit</span> to your links to tag campaigns.</p>"
        + tiles +
        "<div class=card style='margin-top:22px'><p class=small style='margin:0 0 10px'>Last 14 days · visitors</p>"
        + _bars(days, visitors) + "</div>"
        "<div class=grid style='grid-template-columns:1fr 1fr;margin-top:22px'>"
        "<div class=card><p class=small style='margin:0 0 8px'>Top referrers</p>"
        f"<table style='width:100%;border-collapse:collapse'><tr><th style='{thead}'>Source</th>"
        f"<th style='{thead};text-align:right'>Visitors</th><th style='{thead};text-align:right'>Views</th></tr>{refs}</table></div>"
        "<div class=card><p class=small style='margin:0 0 8px'>Top pages</p>"
        f"<table style='width:100%;border-collapse:collapse'><tr><th style='{thead}'>Path</th>"
        f"<th style='{thead};text-align:right'>Views</th></tr>{paths}</table></div>"
        "</div></div>")
    return shell(request, body)


@app.get("/version")
def version():
    import os
    has_claude = os.getenv("ANTHROPIC_API_KEY", "").startswith("sk-ant-")
    has_gemini = bool(os.getenv("GEMINI_API_KEY"))
    try:
        import anthropic  # noqa: F401
        anthropic_installed = True
    except ImportError:
        anthropic_installed = False
    forced = os.getenv("LLM_PROVIDER", "").lower()
    if forced != "gemini" and has_claude:
        active, model = "claude", coach.CLAUDE_MODEL
    elif has_gemini:
        active, model = "gemini", coach.GEMINI_MODEL
    elif has_claude:
        active, model = "claude", coach.CLAUDE_MODEL
    else:
        active, model = "none", None
    return {
        "version": VERSION,
        "llm_provider": active,
        "llm_model": model,
        "has_anthropic_key": has_claude,
        "has_gemini_key": has_gemini,
        "anthropic_installed": anthropic_installed,
        "faceit_enabled": faceit.enabled(),
        "google_enabled": GOOGLE_ENABLED,
        "steam_enabled": STEAM_ENABLED,
        "storage": store.stats(),
    }


@app.get("/api/status/{job_id}")
def status(job_id: str):
    job = JOBS.get(job_id, {"status": "error"})
    return JSONResponse({"status": job["status"], "stage": job.get("stage")})


@app.get("/j/{job_id}", response_class=HTMLResponse)
def job_view(request: Request, job_id: str):
    u = user(request)
    if not u:
        return RedirectResponse("/login", 303)
    job = JOBS.get(job_id)
    if not job or job.get("user_id") != u["id"]:
        # maybe it finished and was saved — go to the report
        if store.get_report(job_id, u["id"]):
            return RedirectResponse(f"/report/{job_id}", 303)
        return shell(request,
                     "<div class='wrap narrow'><p class=eyebrow>Analysis expired"
                     "</p><h1>That analysis is no longer available</h1>"
                     "<p class=lede>It was still processing when the server "
                     "updated, so it didn’t finish. Just upload the demo again — "
                     "it only takes a minute.</p>"
                     "<a class=btn href=/>Analyze a demo</a></div>")

    if job["status"] == "done":
        return RedirectResponse(f"/report/{job_id}", 303)

    if job["status"] == "pick":
        opts = "".join(
            f"<form method=post action=/pick/{job_id}>"
            f"<button name=player value=\"{esc(pl)}\">{esc(pl)}</button></form>"
            for pl in job.get("players", []))
        return shell(request, "<div class='wrap narrow'><p class=eyebrow>Almost "
                     "there</p><h1>Which one is you?</h1>"
                     f"<div class=card><div class=pick>{opts}</div></div></div>")

    if job["status"] == "error":
        return shell(request, "<div class='wrap narrow'><h1>That didn't work</h1>"
                     f"<div class=card><p class=err>{esc(job.get('error'))}</p>"
                     "<p class=small>Make sure it's a GOTV demo (not a POV "
                     "recording), 5v5.</p></div>"
                     "<p class=foot><a href=/>← Back</a></p></div>")

    steps = ["Reading the demo", "Verifying the scoreboard",
             "Analyzing your deaths", "Writing your review"]
    steps_js = "[" + ",".join(f'"{s}"' for s in steps) + "]"
    body = (
        "<div class='wrap narrow'><p class=eyebrow>AI CS2 Analyst</p>"
        "<h1>Reviewing your match…</h1>"
        "<p class=lede id=stage>Working through your demo. ~30–60 seconds.</p>"
        "<div class=card><div class=steps>" +
        "".join(f"<div class=step><span class=dot></span>{s}</div>"
                for s in steps) +
        "</div><div class=bar><i id=bar></i></div></div></div>"
        f"""<script>
const STEPS={steps_js};
async function poll(){{
  try{{
    const j=await (await fetch('/api/status/{job_id}')).json();
    if(['done','pick','error'].includes(j.status)){{location.reload();return;}}
    const i=STEPS.indexOf(j.stage);
    document.querySelectorAll('.step').forEach((el,k)=>{{
      el.classList.toggle('on',k===i);el.classList.toggle('done',k<i);}});
    const bar=document.getElementById('bar');
    if(bar)bar.style.width=(((i<0?0:i)+1)/STEPS.length*100)+'%';
    const st=document.getElementById('stage');
    if(st&&j.stage)st.textContent=j.stage+'…';
  }}catch(e){{}}
  setTimeout(poll,1400);
}}poll();
</script>""")
    return shell(request, body)


@app.get("/report/{rid}", response_class=HTMLResponse)
def report_view(request: Request, rid: str):
    u = user(request)
    if not u:
        return RedirectResponse("/login", 303)
    r = store.get_report(rid, u["id"])
    if not r:
        return shell(request, "<div class='wrap narrow'><p class=err>Report not "
                     "found.</p><p><a href=/>Back to your matches</a></p></div>")
    guest = bool(u.get("is_guest"))
    right = ("<a class='btn ghost' href=/>← My matches</a>"
             + (f"<form method=post action=/delete/{esc(rid)} "
                "onsubmit=\"return confirm('Delete this report?')\">"
                "<button class=del type=submit>Delete</button></form>"
                if not guest else ""))
    topbar = (f"<div class=nav><a class=brand href=/>{LOGO_MARK}"
              "<span>AI CS2 Analyst</span></a>"
              f"<span class=sp></span>{right}</div>")
    guest_bar = ""
    if guest:
        guest_bar = (
            "<div class=wrap style='padding:14px 18px 0'>"
            "<div class=card style='margin:0;border-color:rgba(63,185,80,.4);"
            "background:rgba(63,185,80,.06);display:flex;gap:12px;"
            "align-items:center;flex-wrap:wrap'>"
            "<span style='flex:1;min-width:220px'><b>You're viewing this as a "
            "guest.</b> Sign up free to keep this report, track your progress, "
            "and connect Steam/FACEIT.</span>"
            "<a class=btn href=/signup>Save this report</a></div></div>")
    return HTMLResponse(
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"{FAVICON_LINK}{META}<style>{STYLE}{CS2_SKIN}{BGFX_CSS}"
        ".report{background:transparent!important;background-image:none!important}"
        ".report::before{display:none!important}</style></head><body>"
        f"{BGFX_HTML}{topbar}{guest_bar}{r['html']}{SFX_JS}</body></html>")


@app.post("/delete/{rid}")
def delete(request: Request, rid: str):
    u = user(request)
    if u:
        store.delete_report(rid, u["id"])
    return RedirectResponse("/", 303)
