#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# StoneVast KAS Kaspa 挖矿收益计算器 API
# Python 3.6.8 标准库,零 pip 依赖
# 监听 127.0.0.1:8789,Nginx 反代到 /api/kas/
#
# 数据源:
#   价格: CoinGecko free API (api.coingecko.com)
#   难度/区块奖励: 固定值(KAS 变化慢,可手动更新)
#
# 架构: ThreadingMixIn + HTTPServer (兼容 Python 3.6,无 ThreadingHTTPServer)
#
import json
import time
import os
import sys
import hashlib
import re
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

# ---- 配置 ----
BIND = ("127.0.0.1", 8789)
DATA_DIR = "/www/wwwroot/stonevast/kas-data"
CACHE_SECONDS = 600        # 10 分钟刷新一次价格
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price?ids=kaspa&vs_currencies=usd&include_24hr_change=true"

# KAS 网络固定参数(可手动更新,来源:kaspa.stream + minerstat)
# 2026-10-27 实测:网络算力 316-382 PH/s,难度 3.29e16
# 区块奖励 10 KAS/block,出块间隔 ~1s
KAS_BLOCK_REWARD = 10.0          # KAS per block
KAS_DIFFICULTY = 3.5e16          # 35 Exahash (316-382 PH/s 中位数)
KAS_BLOCKS_PER_DAY = 86400.0     # 1 block per second = 86400/day
KAS_NETWORK_HASH = 3.5e17        # network hashrate 350 PH/s = 3.5e17 H/s
# 每日总产出 = 86400 blocks * 10 KAS = 864,000 KAS/day
KAS_DAILY_TOTAL = KAS_BLOCKS_PER_DAY * KAS_BLOCK_REWARD

# 硬件预设(kHeavyHash H/s,W,参考 hashrate.no)
HW_PRESETS = {
    "rtx3090": {"name": "RTX 3090", "hash": 800e6,   "watt": 320},
    "rtx4090": {"name": "RTX 4090", "hash": 1300e6,  "watt": 450},
    "rtx3080": {"name": "RTX 3080", "hash": 700e6,   "watt": 280},
    "rtx4080": {"name": "RTX 4080", "hash": 1000e6,  "watt": 350},
    "rtx3070": {"name": "RTX 3070", "hash": 600e6,   "watt": 220},
    "rtx4070": {"name": "RTX 4070", "hash": 800e6,   "watt": 260},
    "rtx3060ti": {"name": "RTX 3060 Ti", "hash": 500e6, "watt": 200},
    "rtx4060ti": {"name": "RTX 4060 Ti", "hash": 650e6, "watt": 240},
}

# CORS
CORS_ORIGINS = [
    "https://stonevast.com",
    "https://www.stonevast.com",
    "http://localhost",
    "http://127.0.0.1",
]


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---- 价格缓存 ----
_price_cache = {"price": None, "ts": 0, "err": None}
_price_lock = threading.Lock()


def _fetch_price():
    """从 CoinGecko 拉 KAS/USD,缓存 CACHE_SECONDS"""
    global _price_cache
    now = time.time()
    with _price_lock:
        if _price_cache["price"] is not None and now - _price_cache["ts"] < CACHE_SECONDS:
            return _price_cache
    try:
        req = urllib.request.Request(COINGECKO_URL, headers={"User-Agent": "StoneVast/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        price = float(data["kaspa"]["usd"])
        change = float(data["kaspa"].get("usd_24h_change", 0))
        with _price_lock:
            _price_cache = {
                "price": price,
                "change_24h": change,
                "ts": time.time(),
                "err": None,
            }
    except Exception as e:
        # 用上次缓存,如果有的话
        with _price_lock:
            if _price_cache["price"] is None:
                _price_cache["err"] = str(e)
    return _price_cache


# ---- 计算核心 ----
def _calc(hash_hs, watt, elec_rate_kwh, price_usd):
    """
    hash_hs: H/s
    watt: W
    elec_rate_kwh: $/kWh
    price_usd: $/KAS

    返回 dict: 日/周/月 KAS, 日/周/月 USD, 电费, 净利润, 建议
    """
    if hash_hs <= 0 or watt <= 0 or elec_rate_kwh <= 0 or price_usd <= 0:
        return None

    # 算力占比
    share = hash_hs / KAS_NETWORK_HASH  # e.g. 800MH/s / 2.5PH/s = 3.2e-7
    # 每日 KAS
    kas_per_day = share * KAS_DAILY_TOTAL
    usd_per_day = kas_per_day * price_usd
    # 电费
    kwh_per_day = (watt / 1000.0) * 24.0
    elec_per_day = kwh_per_day * elec_rate_kwh
    profit_per_day = usd_per_day - elec_per_day

    # 盈亏平衡电价:让 profit=0 时的电价
    breakeven_elec = usd_per_day / kwh_per_day if kwh_per_day > 0 else 0

    # 盈亏平衡价格:让 profit=0 时的 KAS 价格
    breakeven_price = elec_per_day / kas_per_day if kas_per_day > 0 else 0

    # 诚实建议
    if profit_per_day > 1:
        advice = "GO"
        advice_color = "#10b981"
        advice_text = "日净利润 > $1,电费吃得下,可以干。"
    elif profit_per_day > 0:
        advice = "MARGINAL"
        advice_color = "#f59e0b"
        advice_text = "能赚钱但薄,价格稍微波动就会亏,适合已有硬件且电费 < $0.08/kWh 的场景。"
    else:
        advice = "NO-GO"
        advice_color = "#ef4444"
        advice_text = "电费吃掉全部收益还不够。当前电价或硬件型号不适合 KAS。"

    return {
        "kas": {
            "day": kas_per_day,
            "week": kas_per_day * 7,
            "month": kas_per_day * 30,
        },
        "usd": {
            "revenue_day": usd_per_day,
            "revenue_month": usd_per_day * 30,
            "elec_day": elec_per_day,
            "elec_month": elec_per_day * 30,
            "profit_day": profit_per_day,
            "profit_month": profit_per_day * 30,
        },
        "elec_kwh_per_day": kwh_per_day,
        "breakeven": {
            "elec_kwh": breakeven_elec,
            "price_usd": breakeven_price,
        },
        "advice": {
            "label": advice,
            "color": advice_color,
            "text": advice_text,
        },
    }


# ---- Handler ----
class KasHandler(BaseHTTPRequestHandler):
    server_version = "StoneVastKas/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # CORS 预检
    def do_OPTIONS(self):
        self._send_cors()
        self.send_response(204)
        self.end_headers()

    def _send_cors(self):
        origin = self.headers.get("Origin", "")
        if origin in CORS_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Credentials", "true")

    def _write_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_cors()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/")
            if not path.startswith("/api/kas"):
                self._write_json({"ok": False, "error": "not_found"}, 404)
                return
            rel = path[len("/api/kas"):] or "/"

            if rel in ("/health", "/"):
                self._write_json({"ok": True, "ts": int(time.time())})

            elif rel == "/stats":
                price_data = _fetch_price()
                self._write_json({
                    "ok": True,
                    "price": price_data.get("price"),
                    "price_change_24h": price_data.get("change_24h"),
                    "price_updated_ts": price_data.get("ts"),
                    "difficulty": KAS_DIFFICULTY,
                    "difficulty_source": "fixed (manual update)",
                    "block_reward": KAS_BLOCK_REWARD,
                    "network_hash": KAS_NETWORK_HASH,
                    "data_ts": int(time.time()),
                    "cache_seconds": CACHE_SECONDS,
                    "note": "难度/网络算力为 2026-10-27 实测固定值(kaspa.stream 316 PH/s,minerstat 382 PH/s,取中位数 350 PH/s),每月手动检查更新。价格每 10 分钟从 CoinGecko 刷新。",
                })

            elif rel == "/hw-presets":
                self._write_json({"ok": True, "presets": HW_PRESETS})

            elif rel == "/calc":
                q = parse_qs(parsed.query)
                try:
                    hash_hs = float(q.get("hash", [0])[0])
                    watt = float(q.get("watt", [0])[0])
                    elec = float(q.get("elec", [0.08])[0])
                except (ValueError, TypeError):
                    self._write_json({"ok": False, "error": "bad_params"}, 400)
                    return
                price_data = _fetch_price()
                price = price_data.get("price")
                if price is None:
                    self._write_json({"ok": False, "error": "price_unavailable",
                                      "detail": price_data.get("err")})
                    return
                result = _calc(hash_hs, watt, elec, price)
                if result is None:
                    self._write_json({"ok": False, "error": "invalid_input"}, 400)
                    return
                self._write_json({
                    "ok": True,
                    "price": price,
                    "price_updated_ts": price_data.get("ts"),
                    "input": {"hash_hs": hash_hs, "watt": watt, "elec_kwh": elec},
                    "result": result,
                    "network": {
                        "hash": KAS_NETWORK_HASH,
                        "difficulty": KAS_DIFFICULTY,
                        "block_reward": KAS_BLOCK_REWARD,
                    },
                })

            else:
                self._write_json({"ok": False, "error": "not_found"}, 404)
        except Exception as e:
            sys.stderr.write("[ERROR] %s\n" % e)
            self._write_json({"ok": False, "error": "server_error", "detail": str(e)}, 500)


def main():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except OSError as e:
        sys.stderr.write("WARN: cannot create %s: %s\n" % (DATA_DIR, e))
    # 预热一次价格
    _fetch_price()
    server = ThreadingHTTPServer(BIND, KasHandler)
    sys.stderr.write("[KasCalc] listening on %s:%d\n" % BIND)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
