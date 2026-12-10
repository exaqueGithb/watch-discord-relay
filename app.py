"""Watch Relay.

A tiny bridge between Discord and the browser on a smartwatch.

The same process runs a Discord bot and a small web server:
  * the web page shows recent messages from one text channel,
  * anything typed in the page is posted to that channel by the bot.

Configuration (environment variables):
  DISCORD_BOT_TOKEN   bot token from the Discord developer portal (required)
  WATCH_PIN           4-digit login PIN for the web page (required in practice)
  DEFAULT_CHANNEL_ID  channel to open first (optional)
  PORT                port to listen on (optional, default 8080)
  PING_URL            own public URL; when set, the app pings itself so that
                      free hosting tiers do not put it to sleep (optional)
"""

import asyncio
import os
import random
import secrets
import time

from aiohttp import web, ClientSession, ClientTimeout
import discord

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

BOT_TOKEN = (os.environ.get("DISCORD_BOT_TOKEN") or "").strip()
PORT = int(os.environ.get("PORT") or 8080)
PING_URL = (os.environ.get("PING_URL") or "").strip()
MESSAGE_LIMIT = 30           # messages per request
MAX_BODY = 5000              # bytes accepted on /api/send
SESSION_TTL = 30 * 24 * 3600  # how long a web login stays valid

WATCH_PIN = (os.environ.get("WATCH_PIN") or "").strip()
if not WATCH_PIN:
    WATCH_PIN = f"{random.randint(0, 9999):04d}"
    print(f"[setup] WATCH_PIN is not set, using one-time PIN {WATCH_PIN}", flush=True)

try:
    DEFAULT_CHANNEL_ID = int(os.environ.get("DEFAULT_CHANNEL_ID") or 0)
except ValueError:
    DEFAULT_CHANNEL_ID = 0

COOKIE_NAME = "wr_session"

# --------------------------------------------------------------------------- #
# Discord client
# --------------------------------------------------------------------------- #

intents = discord.Intents.default()
intents.guilds = True
intents.message_content = True  # required to read message text

bot = discord.Client(intents=intents)


@bot.event
async def on_ready():
    print(f"[bot] logged in as {bot.user} ({len(bot.guilds)} servers)", flush=True)


# --------------------------------------------------------------------------- #
# Web sessions
# --------------------------------------------------------------------------- #

_sessions: dict[str, float] = {}      # token -> expiry
_failures: dict[str, list] = {}       # ip -> [count, first_failure_time]
LOCK_AFTER = 5                        # failures before a short lock
LOCK_SECONDS = 60


def new_session() -> str:
    token = secrets.token_urlsafe(24)
    _sessions[token] = time.time() + SESSION_TTL
    return token


def session_valid(token: str) -> bool:
    expiry = _sessions.get(token)
    if not expiry:
        return False
    if expiry < time.time():
        _sessions.pop(token, None)
        return False
    return True


def request_token(request: web.Request) -> str:
    header = request.headers.get("X-Watch-Token")
    if header:
        return header.strip()
    return request.cookies.get(COOKIE_NAME, "")


def locked(ip: str) -> bool:
    entry = _failures.get(ip)
    if not entry:
        return False
    count, first = entry
    if count < LOCK_AFTER:
        return False
    if time.time() - first > LOCK_SECONDS:
        _failures.pop(ip, None)
        return False
    return True


def note_failure(ip: str) -> None:
    entry = _failures.get(ip)
    if entry is None or time.time() - entry[1] > LOCK_SECONDS:
        _failures[ip] = [1, time.time()]
    else:
        entry[0] += 1


def require_session(handler):
    async def wrapper(request: web.Request):
        if not session_valid(request_token(request)):
            raise web.HTTPUnauthorized(text='{"error":"login required"}',
                                      content_type="application/json")
        return await handler(request)
    return wrapper


# --------------------------------------------------------------------------- #
# Discord helpers
# --------------------------------------------------------------------------- #

async def resolve_channel(channel_id: int):
    channel = bot.get_channel(channel_id)
    if channel is not None:
        return channel
    try:
        return await bot.fetch_channel(channel_id)
    except Exception:
        # not found, no access, or the bot is not connected yet
        return None


def channel_entry(channel) -> dict:
    guild_name = channel.guild.name if getattr(channel, "guild", None) else ""
    return {"id": str(channel.id), "name": channel.name, "guild": guild_name}


def readable_channels() -> list[dict]:
    """Text channels the bot can read and post in, across every server."""
    result = []
    for guild in sorted(bot.guilds, key=lambda g: g.name.lower()):
        me = guild.me
        if me is None:
            continue
        for channel in sorted(guild.text_channels, key=lambda c: c.position):
            perms = channel.permissions_for(me)
            if perms.view_channel and perms.read_message_history:
                entry = channel_entry(channel)
                entry["can_send"] = bool(perms.send_messages)
                result.append(entry)
    return result


def message_entry(message: discord.Message) -> dict:
    return {
        "id": str(message.id),
        "author": message.author.display_name,
        "bot": message.author.bot,
        "time": int(message.created_at.timestamp()),
        "content": message.content,
        "attachments": [
            {"name": a.filename, "url": a.url, "size": a.size}
            for a in message.attachments
        ],
    }


# --------------------------------------------------------------------------- #
# Page
# --------------------------------------------------------------------------- #

PAGE = r"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#000000">
<meta name="mobile-web-app-capable" content="yes">
<title>Watch Relay</title>
<style>
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body {
    margin: 0; height: 100%; background: #000; color: #fff;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Noto Sans KR", sans-serif;
    overscroll-behavior: none;
  }
  body { overflow: hidden; }
  .hidden { display: none !important; }
  .screen { position: fixed; inset: 0; display: flex; flex-direction: column; background: #000; }
  .wrap { width: 100%; max-width: 440px; margin: 0 auto; height: 100%; display: flex; flex-direction: column; }

  /* lock */
  #lock { align-items: center; justify-content: center; padding: 18px; }
  #lock .wrap { justify-content: center; align-items: center; gap: 16px; }
  .brand { font-size: 13px; letter-spacing: 3px; color: #7a7a7e; text-transform: uppercase; }
  #pin-form { display: flex; flex-direction: column; gap: 10px; width: 100%; max-width: 220px; }
  #pin {
    width: 100%; height: 54px; text-align: center; font-size: 26px; letter-spacing: 8px;
    color: #fff; background: #141416; border: 1px solid #2c2c30; border-radius: 14px;
    -moz-appearance: textfield;
  }
  #pin::-webkit-outer-spin-button, #pin::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
  #pin:focus { outline: none; border-color: #5865f2; }
  .btn {
    height: 48px; border: 0; border-radius: 14px; background: #5865f2; color: #fff;
    font-size: 16px; font-weight: 600; letter-spacing: 1px;
  }
  .btn:active { background: #4752c4; }
  .hint { font-size: 12px; color: #8a8a8e; min-height: 16px; text-align: center; }

  /* chat */
  header {
    display: flex; align-items: center; gap: 8px; padding: 6px 10px;
    border-bottom: 1px solid #1d1d20; flex: 0 0 auto;
  }
  #channel-btn {
    flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px;
    height: 36px; padding: 0 10px; border: 0; border-radius: 10px;
    background: #141416; color: #fff; font-size: 14px; text-align: left;
  }
  #channel-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .caret { color: #8a8a8e; font-size: 11px; }
  .dot { width: 9px; height: 9px; border-radius: 50%; background: #6b6b70; flex: 0 0 auto; }
  .dot.on { background: #23a55a; }
  .dot.off { background: #f23f43; }

  #messages { flex: 1 1 auto; overflow-y: auto; padding: 8px 10px 12px; display: flex; flex-direction: column; gap: 9px; }
  .msg { display: flex; flex-direction: column; gap: 2px; }
  .msg .who { font-size: 11px; color: #9aa0b5; display: flex; gap: 6px; align-items: baseline; }
  .msg .who .t { color: #6b6b70; }
  .msg .txt { font-size: 15px; line-height: 1.35; white-space: pre-wrap; word-break: break-word; }
  .msg .att { font-size: 12px; color: #8ab4f8; text-decoration: none; display: block; margin-top: 2px; }
  .empty { color: #6b6b70; font-size: 13px; text-align: center; margin-top: 24px; line-height: 1.5; }
  .more { color: #6b6b70; font-size: 11px; text-align: center; padding: 2px 0 6px; }

  #composer { display: flex; gap: 8px; padding: 8px 10px calc(8px + env(safe-area-inset-bottom)); flex: 0 0 auto; border-top: 1px solid #1d1d20; }
  #text {
    flex: 1; min-width: 0; height: 40px; padding: 0 14px; border-radius: 20px;
    background: #141416; border: 1px solid #2c2c30; color: #fff; font-size: 15px;
  }
  #text:focus { outline: none; border-color: #5865f2; }
  #send { width: 40px; height: 40px; flex: 0 0 auto; border: 0; border-radius: 50%; background: #5865f2; color: #fff; font-size: 18px; }
  #send:active { background: #4752c4; }
  #toast { position: fixed; left: 50%; bottom: 64px; transform: translateX(-50%); background: #f23f43; color: #fff; font-size: 12px; padding: 6px 12px; border-radius: 10px; opacity: 0; transition: opacity .2s; pointer-events: none; }
  #toast.show { opacity: 1; }

  /* channel sheet */
  #sheet { position: fixed; inset: 0; background: #000; display: flex; flex-direction: column; padding: 10px; }
  .sheet-head { display: flex; align-items: center; justify-content: space-between; font-size: 13px; color: #8a8a8e; padding: 2px 4px 8px; }
  #sheet-close { width: 34px; height: 34px; border: 0; border-radius: 10px; background: #141416; color: #fff; font-size: 14px; }
  #channel-list { list-style: none; margin: 0; padding: 0; overflow-y: auto; flex: 1; }
  #channel-list .g { font-size: 11px; color: #6b6b70; padding: 10px 6px 4px; }
  #channel-list li button {
    width: 100%; text-align: left; padding: 11px 10px; margin-bottom: 4px; border: 0;
    border-radius: 10px; background: #141416; color: #fff; font-size: 14px;
  }
  #channel-list li button.sel { outline: 1px solid #5865f2; }
  #channel-list li button .gname { color: #6b6b70; font-size: 11px; margin-right: 6px; }

  /* phones: a little more breathing room than the default */
  @media (max-width: 500px) and (min-height: 551px) {
    header { padding: 8px 12px; }
    #messages { padding: 8px 12px 10px; }
    #composer { padding: 8px 12px calc(8px + env(safe-area-inset-bottom)); }
  }

  /* round watch screens (Galaxy Watch Chrome, 360-480px square).
     The paddings are in vmin so the four corners of the header and the
     composer stay inside the circular bezel at any watch size:
     a box starting 12vmin below the top and inset 20vmin on the sides
     sits inside the circle (the corner needs 17.5vmin there). */
  @media (max-width: 500px) and (max-height: 550px) {
    header {
      padding: 12vmin 20vmin 2vmin;
      border-bottom: 0;
      background-image: linear-gradient(#1d1d20, #1d1d20);
      background-size: calc(100% - 40vmin) 1px;
      background-position: center bottom;
      background-repeat: no-repeat;
    }
    #messages { padding: 2vmin 11vmin; }
    #composer {
      padding: 2vmin 20vmin 12vmin;
      border-top: 0;
      background-image: linear-gradient(#1d1d20, #1d1d20);
      background-size: calc(100% - 40vmin) 1px;
      background-position: center top;
      background-repeat: no-repeat;
    }
    #lock .wrap { padding: 10vmin 12vmin; }
    #sheet { padding: 15vmin 17vmin 11vmin; }
    .sheet-head { padding: 2px 2px 6px; }
    #channel-list { padding-bottom: 9vmin; }
    #toast { bottom: 24vmin; }
  }
</style>
</head>
<body>

<div id="lock" class="screen hidden">
  <div class="wrap">
    <div class="brand">Watch Relay</div>
    <form id="pin-form">
      <input id="pin" type="tel" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off" placeholder="PIN" aria-label="PIN">
      <button class="btn" type="submit">열기</button>
    </form>
    <div class="hint" id="hint"></div>
  </div>
</div>

<div id="app" class="screen hidden">
  <div class="wrap">
    <header>
      <button id="channel-btn" type="button"><span id="channel-name">채널</span><span class="caret">▾</span></button>
      <span id="status" class="dot" title="연결"></span>
    </header>
    <main id="messages"></main>
    <form id="composer">
      <input id="text" type="text" autocomplete="off" placeholder="메시지">
      <button id="send" type="submit" aria-label="보내기">↑</button>
    </form>
  </div>
</div>

<div id="sheet" class="hidden">
  <div class="sheet-head"><span>채널 선택</span><button id="sheet-close" type="button">✕</button></div>
  <ul id="channel-list"></ul>
</div>

<div id="toast"></div>

<script>
(function () {
  var $ = function (s) { return document.querySelector(s); };
  var token = localStorage.getItem('wr_token') || '';
  var channels = [];
  var current = null;
  var lastId = null;
  var firstId = null;
  var seen = {};
  var loading = false;
  var timer = null;

  function show(el) { el.classList.remove('hidden'); }
  function hide(el) { el.classList.add('hidden'); }

  function toast(msg) {
    var t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    setTimeout(function () { t.classList.remove('show'); }, 2200);
  }

  function api(path, opts) {
    opts = opts || {};
    opts.headers = Object.assign({}, opts.headers || {}, token ? { 'X-Watch-Token': token } : {});
    return fetch(path, opts).then(function (res) {
      if (res.status === 401) {
        token = '';
        localStorage.removeItem('wr_token');
        showLock('다시 로그인해 주세요');
        throw new Error('auth');
      }
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok) throw new Error(data.error || ('오류 ' + res.status));
        return data;
      });
    });
  }

  /* ---------- lock ---------- */
  function showLock(msg) {
    if (timer) { clearInterval(timer); timer = null; }
    hide($('#app'));
    show($('#lock'));
    $('#hint').textContent = msg || '';
    $('#pin').value = '';
    setTimeout(function () { $('#pin').focus(); }, 150);
  }

  $('#pin-form').addEventListener('submit', function (e) {
    e.preventDefault();
    var pin = $('#pin').value.trim();
    if (!pin) return;
    api('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin: pin })
    }).then(function (data) {
      token = data.token;
      localStorage.setItem('wr_token', token);
      $('#hint').textContent = '';
      hide($('#lock'));
      start();
    }).catch(function (err) {
      if (err.message !== 'auth') $('#hint').textContent = err.message;
      $('#pin').value = '';
    });
  });

  /* ---------- channel ---------- */
  function setChannel(ch) {
    current = ch;
    if (!ch) return;
    localStorage.setItem('wr_channel', ch.id);
    $('#channel-name').textContent = ch.name;
    lastId = null; firstId = null; seen = {};
    $('#messages').innerHTML = '';
    loadMessages();
  }

  function buildSheet() {
    var list = $('#channel-list');
    list.innerHTML = '';
    if (!channels.length) {
      var li = document.createElement('li');
      li.className = 'empty';
      li.textContent = '읽을 수 있는 채널이 없습니다. 봇을 서버에 초대해 주세요.';
      list.appendChild(li);
      return;
    }
    var group = null;
    channels.forEach(function (ch) {
      if (ch.guild !== group) {
        group = ch.guild;
        var g = document.createElement('li');
        g.className = 'g';
        g.textContent = group || '서버';
        list.appendChild(g);
      }
      var li = document.createElement('li');
      var btn = document.createElement('button');
      btn.type = 'button';
      if (ch.guild) {
        var gn = document.createElement('span');
        gn.className = 'gname';
        gn.textContent = ch.guild;
        btn.appendChild(gn);
      }
      btn.appendChild(document.createTextNode('# ' + ch.name));
      if (current && ch.id === current.id) btn.className = 'sel';
      btn.addEventListener('click', function () {
        hide($('#sheet'));
        if (!current || ch.id !== current.id) setChannel(ch);
      });
      li.appendChild(btn);
      list.appendChild(li);
    });
  }

  $('#channel-btn').addEventListener('click', function () {
    buildSheet();
    show($('#sheet'));
    $('#channel-list').scrollTop = 0;
  });
  $('#sheet-close').addEventListener('click', function () { hide($('#sheet')); });

  /* ---------- messages ---------- */
  function timeLabel(ts) {
    var d = new Date(ts * 1000);
    var now = new Date();
    var hh = ('0' + d.getHours()).slice(-2);
    var mm = ('0' + d.getMinutes()).slice(-2);
    if (d.toDateString() === now.toDateString()) return hh + ':' + mm;
    return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + hh + ':' + mm;
  }

  function node(m) {
    var row = document.createElement('div');
    row.className = 'msg';
    row.setAttribute('data-id', m.id);
    var who = document.createElement('div');
    who.className = 'who';
    var name = document.createElement('span');
    name.textContent = m.author + (m.bot ? ' ·BOT' : '');
    var t = document.createElement('span');
    t.className = 't';
    t.textContent = timeLabel(m.time);
    who.appendChild(name);
    who.appendChild(t);
    row.appendChild(who);
    if (m.content) {
      var txt = document.createElement('div');
      txt.className = 'txt';
      txt.textContent = m.content;
      row.appendChild(txt);
    }
    (m.attachments || []).forEach(function (a) {
      var link = document.createElement('a');
      link.className = 'att';
      link.href = a.url;
      link.target = '_blank';
      link.rel = 'noreferrer';
      link.textContent = '📎 ' + a.name;
      row.appendChild(link);
    });
    return row;
  }

  function nearBottom() {
    var el = $('#messages');
    return el.scrollHeight - el.scrollTop - el.clientHeight < 60;
  }

  function scrollBottom() {
    var el = $('#messages');
    el.scrollTop = el.scrollHeight;
  }

  function appendAll(list) {
    var el = $('#messages');
    var stick = nearBottom();
    list.forEach(function (m) {
      if (seen[m.id]) return;
      seen[m.id] = true;
      el.appendChild(node(m));
    });
    if (stick) scrollBottom();
  }

  function loadMessages() {
    if (!current || loading) return Promise.resolve();
    loading = true;
    var isFirstLoad = !lastId;
    var q = '?channel=' + encodeURIComponent(current.id) + (lastId ? '&after=' + encodeURIComponent(lastId) : '');
    return api('/api/messages' + q).then(function (data) {
      var list = data.messages || [];
      if (data.channel) $('#channel-name').textContent = data.channel.name;
      if (!lastId && !list.length) {
        $('#messages').innerHTML = '<div class="empty">아직 메시지가 없습니다.</div>';
      } else {
        var empty = $('#messages').querySelector('.empty');
        if (empty && list.length) empty.remove();
      }
      appendAll(list);
      if (isFirstLoad) scrollBottom();
      if (list.length) {
        lastId = list[list.length - 1].id;
        if (!firstId) firstId = list[0].id;
      }
      setDot(true);
    }).catch(function (err) {
      if (err.message !== 'auth') setDot(false);
    }).then(function () { loading = false; });
  }

  function loadOlder() {
    if (!current || !firstId || loading) return;
    loading = true;
    var el = $('#messages');
    var prevHeight = el.scrollHeight;
    api('/api/messages?channel=' + encodeURIComponent(current.id) + '&before=' + encodeURIComponent(firstId))
      .then(function (data) {
        var list = data.messages || [];
        if (!list.length) return;
        var frag = document.createDocumentFragment();
        list.forEach(function (m) {
          if (seen[m.id]) return;
          seen[m.id] = true;
          frag.appendChild(node(m));
        });
        el.insertBefore(frag, el.firstChild);
        firstId = list[0].id;
        el.scrollTop = el.scrollHeight - prevHeight;
      })
      .catch(function () {})
      .then(function () { loading = false; });
  }

  $('#messages').addEventListener('scroll', function () {
    if ($('#messages').scrollTop < 24) loadOlder();
  });

  function setDot(ok) {
    var d = $('#status');
    d.className = 'dot ' + (ok ? 'on' : 'off');
  }

  /* ---------- send ---------- */
  $('#composer').addEventListener('submit', function (e) {
    e.preventDefault();
    var input = $('#text');
    var text = input.value.trim();
    if (!text || !current) return;
    input.value = '';
    api('/api/send', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ channel: current.id, content: text })
    }).then(function (data) {
      if (data.message) {
        appendAll([data.message]);
        lastId = data.message.id;
        scrollBottom();
      }
    }).catch(function (err) {
      if (err.message !== 'auth') {
        input.value = text;
        toast(err.message);
      }
    });
  });

  /* ---------- boot ---------- */
  function start() {
    api('/api/state').then(function (st) {
      channels = st.channels || [];
      setDot(st.bot === 'ready');
      var saved = localStorage.getItem('wr_channel');
      var pick = null;
      if (saved) pick = channels.filter(function (c) { return c.id === saved; })[0] || null;
      if (!pick) pick = st.default || channels[0] || null;
      hide($('#lock'));
      show($('#app'));
      if (!pick) {
        $('#channel-name').textContent = '채널 없음';
        $('#messages').innerHTML = '<div class="empty">읽을 수 있는 채널이 없습니다.<br>봇을 서버에 초대하고 채널 권한을 확인해 주세요.</div>';
        return;
      }
      setChannel(pick);
      scrollBottom();
      if (timer) clearInterval(timer);
      timer = setInterval(function () {
        if (document.hidden) return;
        loadMessages();
        api('/api/state').then(function (s) { setDot(s.bot === 'ready'); channels = s.channels || []; }).catch(function () {});
      }, 3000);
    }).catch(function (err) {
      if (err.message !== 'auth') showLock(err.message);
    });
  }

  document.addEventListener('visibilitychange', function () {
    if (!document.hidden && token && current) loadMessages();
  });

  if (token) {
    start();
  } else {
    showLock('');
  }
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
# Handlers
# --------------------------------------------------------------------------- #

async def index(_request: web.Request) -> web.Response:
    return web.Response(text=PAGE, content_type="text/html", charset="utf-8")


async def health(_request: web.Request) -> web.Response:
    payload = {
        "ok": True,
        "bot": "ready" if bot.is_ready() else "starting",
        "user": str(bot.user) if bot.user else None,
        "servers": len(bot.guilds),
        "uptime": int(time.time() - STARTED),
    }
    return web.json_response(payload)


async def login(request: web.Request) -> web.Response:
    ip = request.remote or "?"
    if locked(ip):
        return web.json_response({"error": "잠시 후 다시 시도하세요"}, status=429)

    try:
        data = await request.json()
    except Exception:
        data = {}
    pin = str(data.get("pin", "")).strip()

    if not secrets.compare_digest(pin, WATCH_PIN):
        note_failure(ip)
        return web.json_response({"error": "PIN이 맞지 않습니다"}, status=401)

    _failures.pop(ip, None)
    token = new_session()
    response = web.json_response({"token": token, "expires": int(SESSION_TTL)})
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=SESSION_TTL,
        httponly=True,
        samesite="Lax",
        secure=request.scheme == "https",
        path="/",
    )
    return response


async def logout(request: web.Request) -> web.Response:
    token = request_token(request)
    _sessions.pop(token, None)
    response = web.json_response({"ok": True})
    response.del_cookie(COOKIE_NAME, path="/")
    return response


@require_session
async def state(request: web.Request) -> web.Response:
    channels = readable_channels()
    default = None
    if DEFAULT_CHANNEL_ID:
        default = next((c for c in channels if c["id"] == str(DEFAULT_CHANNEL_ID)), None)
        if default is None:
            default = {"id": str(DEFAULT_CHANNEL_ID), "name": "지정 채널", "guild": ""}
    return web.json_response({
        "bot": "ready" if bot.is_ready() else "starting",
        "channels": channels,
        "default": default,
    })


@require_session
async def messages(request: web.Request) -> web.Response:
    raw = request.query.get("channel", "")
    if not raw.isdigit():
        return web.json_response({"error": "channel required"}, status=400)
    channel = await resolve_channel(int(raw))
    if channel is None:
        return web.json_response({"error": "채널을 찾을 수 없습니다"}, status=404)

    after_raw = request.query.get("after", "")
    before_raw = request.query.get("before", "")

    kwargs = {"limit": MESSAGE_LIMIT}
    try:
        if after_raw.isdigit():
            after = discord.Object(id=int(after_raw))
            found = [m async for m in channel.history(limit=MESSAGE_LIMIT, after=after, oldest_first=True)]
            if found:
                return web.json_response({"messages": [message_entry(m) for m in found]})
            return web.json_response({"messages": []})
        if before_raw.isdigit():
            kwargs["before"] = discord.Object(id=int(before_raw))
    except discord.Forbidden:
        return web.json_response({"error": "메시지를 읽을 권한이 없습니다"}, status=403)
    except discord.HTTPException:
        return web.json_response({"error": "디스코드 응답 오류"}, status=502)

    try:
        history = [m async for m in channel.history(**kwargs)]
    except discord.Forbidden:
        return web.json_response({"error": "메시지를 읽을 권한이 없습니다"}, status=403)
    except discord.HTTPException:
        return web.json_response({"error": "디스코드 응답 오류"}, status=502)

    history.reverse()
    return web.json_response({
        "channel": channel_entry(channel),
        "messages": [message_entry(m) for m in history],
    })


@require_session
async def send(request: web.Request) -> web.Response:
    if request.content_length and request.content_length > MAX_BODY:
        return web.json_response({"error": "too large"}, status=413)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "bad request"}, status=400)

    raw = str(data.get("channel", ""))
    text = str(data.get("content", "")).strip()
    if not raw.isdigit() or not text:
        return web.json_response({"error": "channel and content required"}, status=400)
    if len(text) > 2000:
        return web.json_response({"error": "2000자까지 보낼 수 있습니다"}, status=400)

    channel = await resolve_channel(int(raw))
    if channel is None:
        return web.json_response({"error": "채널을 찾을 수 없습니다"}, status=404)

    try:
        sent = await channel.send(text)
    except discord.Forbidden:
        return web.json_response({"error": "메시지를 보낼 권한이 없습니다"}, status=403)
    except discord.HTTPException:
        return web.json_response({"error": "전송 실패"}, status=502)

    return web.json_response({"ok": True, "message": message_entry(sent)})


async def favicon(_request: web.Request) -> web.Response:
    return web.Response(status=204)


# --------------------------------------------------------------------------- #
# Keep-alive (free hosting tiers sleep when idle)
# --------------------------------------------------------------------------- #

async def keep_alive():
    if not PING_URL:
        return
    url = PING_URL.rstrip("/") + "/health"
    await asyncio.sleep(60)
    async with ClientSession(timeout=ClientTimeout(total=20)) as session:
        while True:
            try:
                async with session.get(url) as response:
                    await response.read()
            except Exception:
                pass
            await asyncio.sleep(600)


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #

STARTED = time.time()


def build_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/favicon.ico", favicon)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/messages", messages)
    app.router.add_post("/api/send", send)
    return app


async def main():
    app = build_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    print(f"[web] listening on 0.0.0.0:{PORT}", flush=True)

    asyncio.create_task(keep_alive())

    if not BOT_TOKEN:
        print("[bot] DISCORD_BOT_TOKEN is not set; web only, no Discord connection", flush=True)
        while True:
            await asyncio.sleep(3600)

    try:
        await bot.start(BOT_TOKEN)
    except discord.LoginFailure:
        print("[bot] the token was rejected by Discord; check DISCORD_BOT_TOKEN", flush=True)
        while True:
            await asyncio.sleep(3600)
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
