#!/usr/bin/env python3
# vote_server.py - StoneVast Monsters Vote API (stdlib only)
# Endpoints:
#   GET  /api/vote/tally           -> {"tally": {...}, "total": N}
#   POST /api/vote/vote            -> body {"id": "wukong", "boost_token": "..."?}
#   GET  /api/vote/verify/<tg_uid> -> {"boost_token": "..."} (TG group member -> 3x)
#   GET  /api/vote/health          -> {"ok": true}

import json
import os
import time
import hashlib
import secrets
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

DATA_DIR = "/www/wwwroot/stonevast/vote-data"
VOTES_FILE = os.path.join(DATA_DIR, "votes.json")
COOLDOWN_FILE = os.path.join(DATA_DIR, "cooldown.json")
BOOST_FILE = os.path.join(DATA_DIR, "boost.json")
TG_TOKEN_FILE = "/root/.secrets/tg_bot_token"
TG_CHAT_ID = "-1004425841910"

COOLDOWN_SECONDS = 86400
BOOST_TTL = 600
BOOST_FACTOR = 3

MONSTER_IDS = ["wukong", "orochi", "fenrir", "medusa", "bahamut", "naga", "quetzal", "dracula"]

ALLOWED_ORIGINS = [
    "https://stonevast.com",
    "https://www.stonevast.com",
    "http://localhost",
    "http://127.0.0.1",
]

_lock = threading.Lock()


def _ensure_dir():
    os.makedirs(DATA_DIR, exist_ok=True)
    for f in (VOTES_FILE, COOLDOWN_FILE, BOOST_FILE):
        if not os.path.exists(f):
            with open(f, "w") as fp:
                json.dump({}, fp)


def _load(path):
    try:
        with open(path, "r") as fp:
            return json.load(fp)
    except Exception:
        return {}


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as fp:
        json.dump(data, fp)
    os.replace(tmp, path)


def _read_tg_token():
    try:
        with open(TG_TOKEN_FILE, "r") as fp:
            return fp.read().strip()
    except Exception:
        return None


def _fingerprint(handler):
    ip = handler.headers.get("CF-Connecting-IP") or \
         handler.headers.get("X-Real-IP") or \
         handler.headers.get("X-Forwarded-For", "").split(",")[0].strip() or \
         handler.client_address[0]
    ua = handler.headers.get("User-Agent", "")
    return hashlib.sha256((ip + "|" + ua).encode()).hexdigest()[:24]


def _json_response(handler, code, payload, origin=None):
    body = json.dumps(payload).encode()
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", origin or "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(body)


def _check_tg_member(tg_uid):
    token = _read_tg_token()
    if not token:
        return False, "tg_token_missing"
    url = "https://api.telegram.org/bot%s/getChatMember?chat_id=%s&user_id=%s" % (
        token, TG_CHAT_ID, tg_uid)
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        if not data.get("ok"):
            return False, "tg_api_error"
        status = data.get("result", {}).get("status", "")
        if status in ("member", "administrator", "creator"):
            return True, status
        return False, status
    except urllib.error.URLError as e:
        return False, "network:" + str(e)


class VoteHandler(BaseHTTPRequestHandler):
    server_version = "StoneVastVote/1.0"

    def log_message(self, fmt, *args):
        pass

    def _origin_ok(self):
        origin = self.headers.get("Origin", "")
        if not origin:
            return "*"
        for allowed in ALLOWED_ORIGINS:
            if origin.startswith(allowed):
                return origin
        return "null"

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self._origin_ok())
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        origin = self._origin_ok()

        if path == "/api/vote/health":
            return _json_response(self, 200, {"ok": True, "ts": int(time.time())}, origin)

        if path == "/api/vote/tally":
            with _lock:
                votes = _load(VOTES_FILE)
            tally = {mid: int(votes.get(mid, 0)) for mid in MONSTER_IDS}
            total = sum(tally.values())
            return _json_response(self, 200, {"tally": tally, "total": total}, origin)

        if path.startswith("/api/vote/verify/"):
            tg_uid = path.rsplit("/", 1)[-1]
            if not tg_uid.isdigit():
                return _json_response(self, 400, {"ok": False, "error": "invalid_uid"}, origin)
            ok, info = _check_tg_member(tg_uid)
            if not ok:
                return _json_response(self, 403, {"ok": False, "error": "not_member", "detail": info}, origin)
            boost_token = secrets.token_urlsafe(24)
            fp = _fingerprint(self)
            with _lock:
                boosts = _load(BOOST_FILE)
                boosts[boost_token] = {"fp": fp, "exp": int(time.time()) + BOOST_TTL, "tg_uid": tg_uid}
                _save(BOOST_FILE, boosts)
            return _json_response(self, 200, {"ok": True, "boost_token": boost_token, "factor": BOOST_FACTOR, "ttl": BOOST_TTL}, origin)

        return _json_response(self, 404, {"ok": False, "error": "not_found"}, origin)

    def do_POST(self):
        path = urlparse(self.path).path
        origin = self._origin_ok()

        if path != "/api/vote/vote":
            return _json_response(self, 404, {"ok": False, "error": "not_found"}, origin)

        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8", "replace")
            data = json.loads(body) if body else {}
        except Exception:
            return _json_response(self, 400, {"ok": False, "error": "bad_json"}, origin)

        monster_id = str(data.get("id", "")).strip().lower()
        if monster_id not in MONSTER_IDS:
            return _json_response(self, 400, {"ok": False, "error": "bad_id"}, origin)

        boost_token = data.get("boost_token")
        fp = _fingerprint(self)
        now = int(time.time())

        with _lock:
            cooldowns = _load(COOLDOWN_FILE)
            last = int(cooldowns.get(fp, 0))
            if now - last < COOLDOWN_SECONDS:
                remaining = COOLDOWN_SECONDS - (now - last)
                return _json_response(self, 429, {"ok": False, "error": "cooldown", "remaining_seconds": remaining}, origin)

            weight = 1
            if boost_token:
                boosts = _load(BOOST_FILE)
                rec = boosts.pop(boost_token, None)
                if rec and rec.get("fp") == fp and rec.get("exp", 0) >= now:
                    weight = BOOST_FACTOR
                    _save(BOOST_FILE, boosts)
                else:
                    _save(BOOST_FILE, boosts)
                    return _json_response(self, 403, {"ok": False, "error": "invalid_boost"}, origin)

            votes = _load(VOTES_FILE)
            votes[monster_id] = int(votes.get(monster_id, 0)) + weight
            _save(VOTES_FILE, votes)

            cooldowns[fp] = now
            _save(COOLDOWN_FILE, cooldowns)

        tally = {mid: int(votes.get(mid, 0)) for mid in MONSTER_IDS}
        return _json_response(self, 200, {"ok": True, "id": monster_id, "weight": weight, "tally": tally, "total": sum(tally.values())}, origin)


def main():
    _ensure_dir()
    addr = ("127.0.0.1", 8787)
    server = ThreadingHTTPServer(addr, VoteHandler)
    print("vote server listening on 127.0.0.1:8787")
    server.serve_forever()


if __name__ == "__main__":
    main()
