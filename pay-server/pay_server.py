#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# StoneVast Pro 链上自助开通服务
# Python 3.6 标准库，零 pip 依赖
# 监听 127.0.0.1:8795，Nginx 反代到 /api/pay/
#
# 作用：买家付 USDT-TRC20 后，把交易哈希(TXID)贴进来，
#       服务端直接查链确认「钱确实到了我们的地址」，然后返回 Pro 密码。
#       全程无人值守，不再需要私聊要密码。
#
# 安全约束：
#   1) 收款地址必须严格等于下方 TRC20_ADDRESS
#   2) 只认 USDT 合约，别的币不算
#   3) 金额 >= MIN_AMOUNT
#   4) 交易必须晚于 START_TS（服务首次启动时间），防止拿历史转账冒领
#   5) 每个 TXID 只能兑换一次（落盘去重）
#   6) 同 IP 每分钟最多 10 次，防暴力枚举
#
import hashlib
import json
import os
import re
import sys
import time
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

# ---------------- 配置 ----------------
BIND = (
    os.environ.get("SV_HOST", "127.0.0.1"),
    int(os.environ.get("PORT", os.environ.get("SV_PORT", "8795"))),
)

DATA_DIR = os.environ.get("SV_DATA_DIR", "/www/wwwroot/stonevast/pay-data")
STATE_FILE = os.path.join(DATA_DIR, "state.json")

# 收款地址（USDT-TRC20，Gate 充币地址，已 base58check 校验）
TRC20_ADDRESS = "TNoUUnknargKhxbA2K8brrqHX7CfYPeMYM"
# 官方 USDT TRC20 合约
USDT_TRC20 = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"

# 首月价 $4.9，允许 1% 误差（防交易所扣手续费导致差 0.01）
MIN_AMOUNT = 4.9 * 0.99
MAX_AMOUNT = 500.0          # 超过这个数视为填错，人工核对

# Pro 密码由托管平台注入；支付默认暂停，需显式开启
PRO_PASSWORD = os.environ.get("PRO_PASSWORD", "")
PAYMENTS_ENABLED = os.environ.get("PAYMENTS_ENABLED", "false").strip().lower() in (
    "1", "true", "yes", "on",
)

# 订阅周期：月付 30 天，年付 365 天（金额 >= 阈值视为年付）
RENEW_DAYS_MONTH = 30
RENEW_DAYS_YEAR = 365
YEAR_PRICE_THRESHOLD = 50.0
DAY_MS = 24 * 60 * 60 * 1000

# 上游接口
TRONGRID_ACCOUNT_TX = ("https://api.trongrid.io/v1/accounts/%s/transactions/trc20"
                       "?only_to=true&limit=200&contract_address=%s"
                       % (TRC20_ADDRESS, USDT_TRC20))
TRONSCAN_TX_INFO = "https://apilist.tronscanapi.com/api/transaction-info?hash=%s"

# 交易列表缓存（减少上游请求）
TX_CACHE_SECONDS = 60
RATE_LIMIT_PER_MIN = 10

CORS_ORIGINS = [
    "https://stonevast.com",
    "https://www.stonevast.com",
    "https://haolinsong32-lang.github.io",
    "http://localhost",
    "http://127.0.0.1",
]

TXID_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# ---------------- 状态 ----------------
_state_lock = threading.Lock()
_state = {"start_ts_ms": None, "used": {}, "orders": []}

_rate_lock = threading.Lock()
_rate = {}   # ip -> [ts, ts, ...]

_tx_cache = {"data": None, "ts": 0}
_tx_cache_lock = threading.Lock()

# PV/UV 站点统计（内存 + 定期落盘）
_visit_lock = threading.Lock()
_visit = {"pv": 0, "uv_ips": {}, "uv": 0}  # uv_ips: ip -> last_ts
VISIT_FILE = os.path.join(DATA_DIR, "visit.json")
UV_WINDOW_SEC = 3600  # UV 1小时内同一 IP 只计 1 次


def _now_ms():
    return int(time.time() * 1000)


def _plan_days(amount):
    """按付款金额判定订阅周期：>= 年付阈值算年付，否则月付"""
    return RENEW_DAYS_YEAR if amount >= YEAR_PRICE_THRESHOLD else RENEW_DAYS_MONTH


def _load_state():
    """加载落盘状态；首次运行时把 start_ts 固定下来（防止历史转账被冒领）"""
    global _state
    os.makedirs(DATA_DIR, exist_ok=True)
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                _state = json.load(f)
        except Exception as e:
            sys.stderr.write("state load fail: %s\n" % e)
            _state = {"start_ts_ms": _now_ms(), "used": {}, "orders": []}
    else:
        _state = {"start_ts_ms": _now_ms(), "used": {}, "orders": []}
        _save_state()
    if not _state.get("start_ts_ms"):
        _state["start_ts_ms"] = _now_ms()
        _save_state()
    sys.stderr.write("pay-server start_ts_ms=%s used=%d\n"
                     % (_state["start_ts_ms"], len(_state.get("used") or {})))


def _save_state():
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(_state, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def _http_get_json(url, timeout=12):
    req = urllib.request.Request(url, headers={
        "User-Agent": "StoneVastPay/1.0",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _rate_ok(ip):
    now = time.time()
    with _rate_lock:
        arr = [t for t in _rate.get(ip, []) if now - t < 60]
        if len(arr) >= RATE_LIMIT_PER_MIN:
            _rate[ip] = arr
            return False
        arr.append(now)
        _rate[ip] = arr
        return True


def _fetch_incoming_txs(force=False):
    """拉取收款地址最近的 TRC20 转入记录（60 秒缓存）"""
    now = time.time()
    with _tx_cache_lock:
        if (not force) and _tx_cache["data"] is not None and now - _tx_cache["ts"] < TX_CACHE_SECONDS:
            return _tx_cache["data"]
    data = _http_get_json(TRONGRID_ACCOUNT_TX)
    rows = data.get("data") or []
    with _tx_cache_lock:
        _tx_cache["data"] = rows
        _tx_cache["ts"] = time.time()
    return rows


def _find_in_list(txid):
    """在转入列表里找 txid，返回 (amount_usdt, from_addr, ts_ms) 或 None"""
    rows = _fetch_incoming_txs()
    for r in rows:
        if str(r.get("transaction_id", "")).lower() != txid.lower():
            continue
        if str(r.get("type", "Transfer")) != "Transfer":
            continue
        # TronGrid 不同版本把代币合约放在 token_address 或 token_info.address，两个都认
        token_info = r.get("token_info") or {}
        token = str(r.get("token_address") or token_info.get("address") or "")
        if token.lower() != USDT_TRC20.lower():
            continue
        to_addr = str(r.get("to", ""))
        if to_addr != TRC20_ADDRESS:
            continue
        try:
            decimals = int(token_info.get("decimals", 6))
        except Exception:
            decimals = 6
        try:
            amount = float(r.get("value", 0)) / (10 ** decimals)
        except Exception:
            amount = 0.0
        ts = int(r.get("block_timestamp", 0))
        return (amount, str(r.get("from", "")), ts)
    return None


def _fallback_tronscan(txid):
    """列表里没找到（可能刚进块还没进索引），用 Tronscan 单笔查询兜底"""
    d = _http_get_json(TRONSCAN_TX_INFO % txid)
    if not d or d.get("contractRet") != "SUCCESS":
        return None
    info = d.get("trc20TransferInfo") or []
    for it in info:
        to_addr = str(it.get("to_address", ""))
        if to_addr != TRC20_ADDRESS:
            continue
        token = str(it.get("contract_address", ""))
        if token.lower() != USDT_TRC20.lower():
            continue
        try:
            decimals = int(it.get("decimals", 6))
            amount = float(it.get("amount_str", 0)) / (10 ** decimals)
        except Exception:
            amount = 0.0
        return (amount, str(it.get("from_address", "")), int(d.get("timestamp", 0)))
    return None


def verify_txid(txid):
    """核心校验，返回 (ok, payload)"""
    txid = (txid or "").strip().lower()
    if not TXID_RE.match(txid):
        return False, {"error": "INVALID_TXID", "message": "交易哈希格式不对，应为 64 位十六进制"}

    with _state_lock:
        rec = (_state.get("used") or {}).get(txid)
        if rec:
            # 已兑换过：原付款人可随时重新取回当前密码（密码轮换后的续期也走这里）
            amount0 = float(rec.get("amount") or 0)
            first_at = int(rec.get("first_at") or rec.get("ts") or _now_ms())
            exp = int(rec.get("expires_at") or (first_at + _plan_days(amount0) * DAY_MS))
            now_ms = _now_ms()
            days_left = int((exp - now_ms) / DAY_MS)
            if days_left <= 0:
                return False, {"error": "EXPIRED",
                               "message": "这笔付款的订阅已于 %s 到期，请重新付款续订。"
                                          % time.strftime("%Y-%m-%d", time.localtime(exp / 1000)),
                               "expires_at": time.strftime("%Y-%m-%d", time.localtime(exp / 1000)),
                               "days_left": 0}
            rec["last_at"] = now_ms
            rec["access_count"] = int(rec.get("access_count") or 0) + 1
            _save_state()
            return True, {
                "password": PRO_PASSWORD,
                "amount": round(amount0, 4),
                "from": rec.get("from", ""),
                "paid_at": time.strftime("%Y-%m-%d %H:%M UTC",
                                         time.gmtime((rec.get("tx_ms") or first_at) / 1000)),
                "expires_at": time.strftime("%Y-%m-%d", time.localtime(exp / 1000)),
                "expires_ts": exp,
                "days_left": days_left,
                "is_renewal": True,
            }

    hit = None
    try:
        hit = _find_in_list(txid)
        if hit is None:
            hit = _fallback_tronscan(txid)
    except urllib.error.URLError as e:
        return False, {"error": "UPSTREAM_ERROR", "message": "链上查询暂时不可用，请 1 分钟后重试（%s）" % e}
    except Exception as e:
        return False, {"error": "UPSTREAM_ERROR", "message": "链上查询异常，请稍后重试（%s）" % e}

    if hit is None:
        return False, {"error": "NOT_FOUND",
                       "message": "链上还没查到这笔交易。刚付款请等 1-2 分钟让区块确认后再试；"
                                  "如果确认地址/币种无误仍查不到，说明付到了别的地址或别的链。"}

    amount, from_addr, tx_ms = hit

    start_ts = _state.get("start_ts_ms") or 0
    if tx_ms and tx_ms < start_ts:
        return False, {"error": "TOO_OLD",
                       "message": "这笔交易发生在开通服务之前，不能用于本次兑换。请用新付款的交易哈希。"}

    if amount < MIN_AMOUNT:
        return False, {"error": "AMOUNT_TOO_LOW",
                       "message": "到账 %.4f USDT，低于首月价 $4.9。请补足或确认是否付错金额。" % amount}

    if amount > MAX_AMOUNT:
        return False, {"error": "AMOUNT_TOO_HIGH",
                       "message": "到账 %.2f USDT，超出单笔上限，请私聊支持人工处理。" % amount}

    # 通过 —— 落盘建档
    with _state_lock:
        if txid in (_state.get("used") or {}):
            return False, {"error": "ALREADY_USED", "message": "这笔交易刚刚已被兑换。"}
        now_ms = _now_ms()
        days = _plan_days(amount)
        exp = now_ms + days * DAY_MS
        _state.setdefault("used", {})[txid] = {
            "ts": now_ms,
            "first_at": now_ms,
            "last_at": now_ms,
            "amount": round(amount, 6),
            "from": from_addr,
            "tx_ms": tx_ms,
            "expires_at": exp,
            "access_count": 1,
        }
        _state.setdefault("orders", []).append({
            "txid": txid,
            "amount": round(amount, 6),
            "from": from_addr,
            "tx_ms": tx_ms,
            "at": now_ms,
        })
        if len(_state["orders"]) > 2000:
            _state["orders"] = _state["orders"][-2000:]
        _save_state()

    sys.stderr.write("PAID OK txid=%s amount=%.4f from=%s plan=%dd\n"
                     % (txid, amount, from_addr, days))

    return True, {
        "password": PRO_PASSWORD,
        "amount": round(amount, 4),
        "from": from_addr,
        "paid_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(tx_ms / 1000)) if tx_ms else "",
        "expires_at": time.strftime("%Y-%m-%d", time.localtime(exp / 1000)),
        "expires_ts": exp,
        "days_left": days,
        "is_renewal": False,
    }


# ---------------- HTTP ----------------
class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class PayHandler(BaseHTTPRequestHandler):
    server_version = "StoneVastPay/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _cors(self):
        origin = self.headers.get("Origin", "")
        if origin in CORS_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Credentials", "true")

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._cors()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _client_ip(self):
        fwd = self.headers.get("X-Forwarded-For")
        if fwd:
            return fwd.split(",")[0].strip()
        return self.client_address[0]

    @staticmethod
    def _norm_path(raw):
        """Nginx 不做前缀剥离，这里手动去掉 /api/pay"""
        p = raw or "/"
        if p.startswith("/api/pay"):
            p = p[len("/api/pay"):]
        p = p.rstrip("/")
        return p or "/"

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        path = self._norm_path(u.path)
        if path in ("/", "/health"):
            return self._json({
                "ok": True,
                "service": "stonevast-pay",
                "address": TRC20_ADDRESS,
                "min_amount": 4.9,
                "orders": len(_state.get("orders") or []),
                "payments_enabled": PAYMENTS_ENABLED,
            })
        if path == "/verify":
            qs = parse_qs(u.query)
            txid = (qs.get("txid") or [""])[0]
            return self._handle_verify(txid)
        if path == "/pwd-hash":
            # 前端动态拿密码哈希，密码轮换后无需改任何 HTML
            return self._json({
                "ok": True,
                "hash": hashlib.sha256(PRO_PASSWORD.encode("utf-8")).hexdigest(),
            })
        if path == "/status":
            qs = parse_qs(u.query)
            txid = (qs.get("txid") or [""])[0].strip().lower()
            return self._handle_status(txid)
        if path == "/visit":
            return self._handle_visit(u)
        return self._json({"ok": False, "error": "NOT_FOUND", "message": "unknown path"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        path = self._norm_path(u.path)
        if path != "/verify":
            return self._json({"ok": False, "error": "NOT_FOUND"}, 404)
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(min(n, 4096)) if n else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "BAD_BODY", "message": "请求体不是合法 JSON"}, 400)
        return self._handle_verify(str(body.get("txid", "")))

    def _handle_verify(self, txid):
        if not PAYMENTS_ENABLED:
            return self._json({"ok": False, "error": "PAYMENTS_PAUSED",
                               "message": "支付 API 迁移期间暂停收款和自助激活"}, 503)
        ip = self._client_ip()
        if not _rate_ok(ip):
            return self._json({"ok": False, "error": "RATE_LIMIT",
                               "message": "查询太频繁，请 1 分钟后再试"}, 429)
        ok, payload = verify_txid(txid)
        if ok:
            return self._json({"ok": True, "coin": "USDT-TRC20", **payload})
        return self._json({"ok": False, **payload})

    def _handle_status(self, txid):
        """只查订阅状态，不返回密码（供「我的订阅何时到期」展示）"""
        if not TXID_RE.match(txid):
            return self._json({"ok": False, "error": "INVALID_TXID",
                               "message": "交易哈希格式不对"}, 400)
        with _state_lock:
            rec = (_state.get("used") or {}).get(txid)
            if not rec:
                return self._json({"ok": False, "error": "NOT_FOUND",
                                   "message": "没有这笔付款的订阅记录"})
            amount = float(rec.get("amount") or 0)
            first_at = int(rec.get("first_at") or rec.get("ts") or _now_ms())
            exp = int(rec.get("expires_at") or (first_at + _plan_days(amount) * DAY_MS))
        now_ms = _now_ms()
        days_left = int((exp - now_ms) / DAY_MS)
        return self._json({
            "ok": True,
            "amount": round(amount, 4),
            "expires_at": time.strftime("%Y-%m-%d", time.localtime(exp / 1000)),
            "days_left": max(days_left, 0),
            "active": days_left > 0,
            "plan": "year" if _plan_days(amount) == RENEW_DAYS_YEAR else "month",
        })

    def _handle_visit(self, u):
        """站点 PV/UV 统计。mode=hit 计入一次 PV，mode=get 仅返回当前值"""
        qs = parse_qs(u.query)
        mode = (qs.get("mode") or ["get"])[0]
        ip = self._client_ip()
        now = time.time()
        with _visit_lock:
            # 清理过期 UV（>1 小时）
            expired = [k for k, ts in _visit["uv_ips"].items() if now - ts > UV_WINDOW_SEC]
            for k in expired:
                del _visit["uv_ips"][k]
            if mode == "hit":
                _visit["pv"] += 1
                if ip not in _visit["uv_ips"]:
                    _visit["uv_ips"][ip] = now
                    _visit["uv"] = len(_visit["uv_ips"])
                else:
                    _visit["uv_ips"][ip] = now  # 活跃用户刷新
                # 落盘（简单定时：每 hit 20 次落一次）
                if _visit["pv"] % 20 == 0:
                    try:
                        tmp = VISIT_FILE + ".tmp"
                        with open(tmp, "w") as f:
                            json.dump({"pv": _visit["pv"], "uv": _visit["uv"],
                                       "uv_ips_count": len(_visit["uv_ips"])}, f)
                        os.replace(tmp, VISIT_FILE)
                    except Exception:
                        pass
            return self._json({
                "pv": _visit["pv"],
                "uv": _visit["uv"],
            })


def main():
    if not PRO_PASSWORD:
        raise RuntimeError("PRO_PASSWORD environment variable is required")
    _load_state()
    srv = ThreadingHTTPServer(BIND, PayHandler)
    sys.stderr.write("pay-server listening on %s:%d\n" % BIND)
    srv.serve_forever()


if __name__ == "__main__":
    main()
