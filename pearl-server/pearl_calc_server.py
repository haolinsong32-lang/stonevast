#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# StoneVast Pearl (PRL) 挖矿收益计算器 API
# Python 3.6.8 标准库,零 pip 依赖
# 监听 127.0.0.1:8791,Nginx 反代到 /api/pearl/
#
# 数据源:
#   价格: CoinGecko free API (id: pearl-2)
#   网络算力/日产出: 固定值(2026-10-27 实测,每月手动校准)
#
# 架构: ThreadingMixIn + HTTPServer (兼容 Python 3.6,无 ThreadingHTTPServer)
#
import json
import time
import os
import sys
import threading
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs

# ---- 配置 ----
BIND = ("127.0.0.1", 8791)
DATA_DIR = "/www/wwwroot/stonevast/pearl-data"
CACHE_SECONDS = 600        # 10 分钟刷新一次价格
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price?ids=pearl-2&vs_currencies=usd&include_24hr_change=true"

# Pearl 网络固定参数(2026-11-12 更新,每周校准)
# 网络算力来源: PANews 2026-11 报道 85.52 EH/s (从 51.56 EH/s 上涨)
# 日产出来源: 736,000 PRL/天 (全网固定 emission)
PEARL_NETWORK_HASH = 85.52e18      # 85.52 EH/s in H/s
PEARL_DAILY_TOTAL = 736000.0       # PRL per day (全网)

# 硬件预设(PearlHash H/s,W)
# rtx4090: 三源实测中位 (kryptex 293 / hashrate.no 308 / pearl-trade 230 TH/s)
# 其余: 按 4090 性能比例估算,前端标注 estimated,提醒用户自测
HW_PRESETS = {
    "rtx4090":   {"name": "RTX 4090",    "hash": 293e12, "watt": 450, "estimated": False},
    "rtx4080":   {"name": "RTX 4080",    "hash": 235e12, "watt": 380, "estimated": True},
    "rtx3090":   {"name": "RTX 3090",    "hash": 180e12, "watt": 350, "estimated": True},
    "rtx4070":   {"name": "RTX 4070",    "hash": 160e12, "watt": 260, "estimated": True},
    "rtx3080":   {"name": "RTX 3080",    "hash": 150e12, "watt": 320, "estimated": True},
    "rtx3060ti": {"name": "RTX 3060 Ti", "hash": 110e12, "watt": 200, "estimated": True},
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
    """从 CoinGecko 拉 PRL/USD,缓存 CACHE_SECONDS"""
    global _price_cache
    now = time.time()
    with _price_lock:
        if _price_cache["price"] is not None and now - _price_cache["ts"] < CACHE_SECONDS:
            return _price_cache
    try:
        req = urllib.request.Request(COINGECKO_URL, headers={"User-Agent": "StoneVast/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        price = float(data["pearl-2"]["usd"])
        change = float(data["pearl-2"].get("usd_24h_change", 0))
        with _price_lock:
            _price_cache = {
                "price": price,
                "change_24h": change,
                "ts": time.time(),
                "err": None,
            }
    except Exception as e:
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
    price_usd: $/PRL
    """
    if hash_hs <= 0 or watt <= 0 or elec_rate_kwh <= 0 or price_usd <= 0:
        return None

    # 算力占比
    share = hash_hs / PEARL_NETWORK_HASH
    # 每日 PRL
    prl_per_day = share * PEARL_DAILY_TOTAL
    usd_per_day = prl_per_day * price_usd
    # 电费
    kwh_per_day = (watt / 1000.0) * 24.0
    elec_per_day = kwh_per_day * elec_rate_kwh
    profit_per_day = usd_per_day - elec_per_day

    # 盈亏平衡电价
    breakeven_elec = usd_per_day / kwh_per_day if kwh_per_day > 0 else 0
    # 盈亏平衡 PRL 价格
    breakeven_price = elec_per_day / prl_per_day if prl_per_day > 0 else 0

    # 诚实建议(Pearl 专属风险提示)
    if profit_per_day > 1:
        advice = "GO"
        advice_color = "#10b981"
        advice_text = ("当前快照盈利。但注意:Pearl 网络算力正在快速增长,算力每翻1倍日产币减半;"
                       "PRL 6个月涨13倍后正从顶部回落,存在均值回归风险。按盈亏平衡价 $%.3f 决策,别按峰值收益决策。" % breakeven_price)
    elif profit_per_day > 0:
        advice = "MARGINAL"
        advice_color = "#f59e0b"
        advice_text = ("薄利。Pearl 价格波动极大(6个月13倍),算力持续涌入,"
                       "任一变量恶化即转亏。只适合已有硬件+低吸电价的场景,不建议为此购卡。")
    else:
        advice = "NO-GO"
        advice_color = "#ef4444"
        advice_text = "电费吃掉全部收益还不够。当前电价或硬件型号不适合 Pearl。"

    return {
        "prl": {
            "day": prl_per_day,
            "week": prl_per_day * 7,
            "month": prl_per_day * 30,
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
        "risk": {
            "network_hash_growth": "Pearl 网络算力正快速增长(矿工涌入),算力每翻1倍,日产币减半",
            "price_volatility": "PRL 6个月内从 $0.169 涨至 $2.19(13倍),当前已从 ATH 回落,均值回归风险高",
            "snapshot": "所有数字为当前快照,未来会变,请每周重算",
        },
    }


# ---- Handler ----
class PearlHandler(BaseHTTPRequestHandler):
    server_version = "StoneVastPearl/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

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
            if not path.startswith("/api/pearl"):
                self._write_json({"ok": False, "error": "not_found"}, 404)
                return
            rel = path[len("/api/pearl"):] or "/"

            if rel in ("/health", "/"):
                self._write_json({"ok": True, "ts": int(time.time())})

            elif rel == "/stats":
                price_data = _fetch_price()
                self._write_json({
                    "ok": True,
                    "coin": "Pearl (PRL)",
                    "coingecko_id": "pearl-2",
                    "price": price_data.get("price"),
                    "price_change_24h": price_data.get("change_24h"),
                    "price_updated_ts": price_data.get("ts"),
                    "network_hash": PEARL_NETWORK_HASH,
                    "daily_emission": PEARL_DAILY_TOTAL,
                    "data_ts": int(time.time()),
                    "cache_seconds": CACHE_SECONDS,
                    "note": ("网络算力 85.52 EH/s 为 2026-11-12 更新(PANews 报道,从 51.56 EH/s 上涨);"
                             "日产出 736,000 PRL/天 全网固定 emission;每周手动校准。"
                             "价格每 10 分钟从 CoinGecko(pearl-2) 刷新。"),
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
                        "hash": PEARL_NETWORK_HASH,
                        "daily_emission": PEARL_DAILY_TOTAL,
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
    _fetch_price()
    server = ThreadingHTTPServer(BIND, PearlHandler)
    sys.stderr.write("[PearlCalc] listening on %s:%d\n" % BIND)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
