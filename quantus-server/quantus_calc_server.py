#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# StoneVast Quantus (QUAN/QTC) 挖矿收益计算器 API
# Python 3.6.8 标准库,零 pip 依赖
# 监听 127.0.0.1:8793,Nginx 反代到 /api/quantus/
#
# 数据源:
#   价格: CoinGecko free API (id: quantus)
#   网络算力/日产出: 固定值(2026-10-28 快照,每月手动校准)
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
BIND = ("127.0.0.1", 8793)
DATA_DIR = "/www/wwwroot/stonevast/quantus-data"
CACHE_SECONDS = 600        # 10 分钟刷新一次价格
COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price?ids=quantus&vs_currencies=usd&include_24hr_change=true"

# Quantus 网络固定参数(2026-10-28 快照,每月手动校准)
# 算法: QPoW (Poseidon2 哈希),纯 GPU 无 ASIC,主网 2026-09 上线(币龄约 6 周)
# 网络算力: 32.03 TH/s(9 月峰值 24.4 TH/s,仍在上涨——收益会持续稀释)
# 日产出: 块奖励 0.30 QUAN x 块时间 14.46s -> 约 1793 QUAN/天
QUANTUS_NETWORK_HASH = 32.03e12    # 32.03 TH/s in H/s
QUANTUS_DAILY_TOTAL = 1793.0       # QUAN per day (全网)

# 硬件预设(QPoW H/s,W)
# rtx4090: 调优实测 1280 MH/s @ 297W
# rtx4090_conservative: 保守值 900 MH/s @ 360W (估算,estimated=True)
HW_PRESETS = {
    "rtx4090":              {"name": "RTX 4090 (调优 tuned)",  "hash": 1280e6, "watt": 297, "estimated": False},
    "rtx4090_conservative": {"name": "RTX 4090 (保守 est.)",   "hash": 900e6,  "watt": 360, "estimated": True},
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
    """从 CoinGecko 拉 QUAN/USD,缓存 CACHE_SECONDS"""
    global _price_cache
    now = time.time()
    with _price_lock:
        if _price_cache["price"] is not None and now - _price_cache["ts"] < CACHE_SECONDS:
            return _price_cache
    try:
        req = urllib.request.Request(COINGECKO_URL, headers={"User-Agent": "StoneVast/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        price = float(data["quantus"]["usd"])
        change = float(data["quantus"].get("usd_24h_change", 0))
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
    price_usd: $/QUAN
    """
    if hash_hs <= 0 or watt <= 0 or elec_rate_kwh <= 0 or price_usd <= 0:
        return None

    # 算力占比
    share = hash_hs / QUANTUS_NETWORK_HASH
    # 每日 QUAN
    quan_per_day = share * QUANTUS_DAILY_TOTAL
    usd_per_day = quan_per_day * price_usd
    # 电费
    kwh_per_day = (watt / 1000.0) * 24.0
    elec_per_day = kwh_per_day * elec_rate_kwh
    profit_per_day = usd_per_day - elec_per_day

    # 盈亏平衡电价
    breakeven_elec = usd_per_day / kwh_per_day if kwh_per_day > 0 else 0
    # 盈亏平衡 QUAN 价格
    breakeven_price = elec_per_day / quan_per_day if quan_per_day > 0 else 0

    # 诚实建议(Quantus 专属风险提示)
    if profit_per_day > 1:
        advice = "GO"
        advice_color = "#10b981"
        advice_text = ("当前快照盈利。但注意:Quantus 主网上线仅约 6 周,24h 交易量约 $532K 且几乎只在 SafeTrade 单所交易,"
                       "流动性极低;网络算力仍在上涨,你的日产币会被持续稀释。按盈亏平衡价 $%.3f 决策,别按峰值收益决策。" % breakeven_price)
    elif profit_per_day > 0:
        advice = "MARGINAL"
        advice_color = "#f59e0b"
        advice_text = ("薄利。Quantus 币龄仅约 6 周、单所交易、交易量低于 $1M 流动性红线,"
                       "价格或算力稍动即转亏。只适合已有硬件+低吸电价的场景,不建议为此购卡。")
    else:
        advice = "NO-GO"
        advice_color = "#ef4444"
        advice_text = "电费吃掉全部收益还不够。当前电价或硬件型号不适合 Quantus。"

    return {
        "quan": {
            "day": quan_per_day,
            "week": quan_per_day * 7,
            "month": quan_per_day * 30,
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
            "liquidity": "24h 交易量约 $532K,低于 $1M 流动性红线;几乎只在 SafeTrade 单所交易,出货深度极浅",
            "coin_age": "主网 2026-09 上线,币龄仅约 6 周,未经任何完整市场周期检验;距 ATH $186 约 -60%",
            "network_hash_growth": "网络算力 32.03 TH/s 且仍在上涨(9 月峰值 24.4 TH/s),算力每翻 1 倍日产币减半",
            "snapshot": "所有数字为当前快照,未来会变,请每周重算",
        },
    }


# ---- Handler ----
class QuantusHandler(BaseHTTPRequestHandler):
    server_version = "StoneVastQuantus/1.0"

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
            if not path.startswith("/api/quantus"):
                self._write_json({"ok": False, "error": "not_found"}, 404)
                return
            rel = path[len("/api/quantus"):] or "/"

            if rel in ("/health", "/"):
                self._write_json({"ok": True, "ts": int(time.time())})

            elif rel == "/stats":
                price_data = _fetch_price()
                self._write_json({
                    "ok": True,
                    "coin": "Quantus (QUAN/QTC)",
                    "coingecko_id": "quantus",
                    "price": price_data.get("price"),
                    "price_change_24h": price_data.get("change_24h"),
                    "price_updated_ts": price_data.get("ts"),
                    "network_hash": QUANTUS_NETWORK_HASH,
                    "daily_emission": QUANTUS_DAILY_TOTAL,
                    "data_ts": int(time.time()),
                    "cache_seconds": CACHE_SECONDS,
                    "note": ("算法 QPoW (Poseidon2),纯 GPU 无 ASIC;主网 2026-09 上线,币龄约 6 周。"
                             "网络算力 32.03 TH/s 为 2026-10-28 快照(仍在上涨);日产出 1,793 QUAN/天"
                             "(块奖励 0.30 x 块时间 14.46s);每月手动校准。"
                             "价格每 10 分钟从 CoinGecko(quantus) 刷新。"
                             "风险提示: 24h 交易量约 $532K,几乎只在 SafeTrade 单所交易。"),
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
                        "hash": QUANTUS_NETWORK_HASH,
                        "daily_emission": QUANTUS_DAILY_TOTAL,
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
    server = ThreadingHTTPServer(BIND, QuantusHandler)
    sys.stderr.write("[QuantusCalc] listening on %s:%d\n" % BIND)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
