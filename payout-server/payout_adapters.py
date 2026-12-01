#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import decimal
import json
import re
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


_PAYMENT_RE = re.compile(
    r"^(?P<txid>[0-9a-fA-F]{64}):(?P<amount>[0-9]+)(?::[0-9]+)?$"
)


class PayoutAdapter(object):
    """只读采集合约；实现必须经链文档与已知交易核验后才能标为 full。"""

    verification_level = "unverified"

    def collect(self, config):
        raise NotImplementedError("a verified read-only adapter is required")


class AdapterUnavailable(Exception):
    pass


class UnconfiguredAdapter(PayoutAdapter):
    def collect(self, config):
        raise AdapterUnavailable("chain adapter is not configured")


class UnsupportedAdapter(PayoutAdapter):
    def collect(self, config):
        raise AdapterUnavailable("chain adapter is not supported")


class KryptexPrlAdapter(PayoutAdapter):
    """未核验 worker 归属前，不采集或推断任何 Kryptex 付款。"""

    verification_level = "unverified"
    availability = "unavailable"

    def collect(self, config):
        raise AdapterUnavailable("Kryptex PRL worker attribution is not verified")


def _integer(value, name):
    if isinstance(value, bool):
        raise AdapterUnavailable("%s must be an integer" % name)
    try:
        result = int(value)
    except (TypeError, ValueError, decimal.InvalidOperation):
        raise AdapterUnavailable("%s must be an integer" % name)
    if result < 0 or str(value).strip() != str(result):
        raise AdapterUnavailable("%s must be a non-negative integer" % name)
    return result


def _atomic(value, name):
    return str(_integer(value, name))


def _number_text(value, name):
    if isinstance(value, bool):
        raise AdapterUnavailable("%s must be numeric" % name)
    try:
        number = decimal.Decimal(str(value))
    except decimal.InvalidOperation:
        raise AdapterUnavailable("%s must be numeric" % name)
    if not number.is_finite() or number < 0:
        raise AdapterUnavailable("%s must be non-negative and finite" % name)
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _default_fetch_json(url):
    request = Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "StoneVast-Payouts/1.0"},
    )
    with urlopen(request, timeout=25) as response:
        return json.loads(response.read().decode("utf-8"), parse_float=decimal.Decimal)


class HeroMinersPrlAdapter(PayoutAdapter):
    """HeroMiners 提供付款分类，Pearl Blockbook 独立核验链上输出。"""

    verification_level = "full"

    def __init__(self, fetch_json=None, now=None, minimum_confirmations=10):
        self.fetch_json = fetch_json or _default_fetch_json
        self.now = now or (lambda: int(time.time()))
        self.minimum_confirmations = minimum_confirmations

    def _fetch(self, url):
        try:
            value = self.fetch_json(url)
        except Exception as error:
            raise AdapterUnavailable("public upstream unavailable") from error
        if not isinstance(value, dict):
            raise AdapterUnavailable("upstream response must be an object")
        return value

    def _observation(self, config, payment, observed_at):
        txid = payment.group("txid").lower()
        expected_atomic = _atomic(payment.group("amount"), "payment amount")
        transaction = self._fetch(
            "https://blockbook.pearlresearch.ai/api/v2/tx/" + txid
        )
        if str(transaction.get("txid", "")).lower() != txid:
            raise AdapterUnavailable("chain transaction identity mismatch")
        confirmations = _integer(transaction.get("confirmations"), "confirmations")
        outputs = transaction.get("vout")
        if not isinstance(outputs, list):
            raise AdapterUnavailable("chain outputs are unavailable")

        matches = []
        for output in outputs:
            if not isinstance(output, dict):
                continue
            addresses = output.get("addresses")
            if not isinstance(addresses, list) or config["address"] not in addresses:
                continue
            matches.append({
                "outputIndex": _integer(output.get("n"), "output index"),
                "amountAtomic": _integer(output.get("value"), "output amount"),
            })
        if not matches or sum(item["amountAtomic"] for item in matches) != int(expected_atomic):
            raise AdapterUnavailable("pool payment does not match chain outputs")

        block_height = transaction.get("blockHeight")
        block_time = transaction.get("blockTime")
        status = "finality" if confirmations >= self.minimum_confirmations else "pending"
        observations = []
        for match in matches:
            observations.append({
                "chain": "PRL",
                "asset": "PRL",
                "txid": txid,
                "outputIndex": str(match["outputIndex"]),
                "logIndex": None,
                "amountAtomic": match["amountAtomic"],
                "precision": config.get("precision", 8),
                "blockHeight": (
                    _integer(block_height, "block height")
                    if confirmations and block_height is not None else None
                ),
                "blockTime": (
                    _integer(block_time, "block time") if block_time is not None else None
                ),
                "observedAt": observed_at,
                "confirmations": confirmations,
                "finality": "probabilistic",
                "status": status,
                "source": "herominers+pearl-blockbook",
                "category": "pool",
                "verification": "full",
                "quoteId": None,
                "internal": False,
                "change": False,
                "evidence": {
                    "key": "herominers-blockbook:%s:%s" % (txid, match["outputIndex"]),
                    "url": (
                        "https://explorer.pearlresearch.ai/tx/%s?network=mainnet" % txid
                    ),
                },
                "cursor": None,
            })
        return observations

    def collect(self, config):
        if config.get("chain") != "PRL" or config.get("asset") != "PRL":
            raise AdapterUnavailable("HeroMiners PRL adapter requires PRL configuration")
        address = config.get("address", "")
        if not isinstance(address, str) or not address.startswith("prl1"):
            raise AdapterUnavailable("a native prl1 public address is required")
        observed_at = _integer(self.now(), "observedAt")
        pool_url = "https://pearl.herominers.com/api/stats_address?" + urlencode({
            "address": address,
        })
        pool = self._fetch(pool_url)
        stats = pool.get("stats")
        payments = pool.get("payments", [])
        workers = pool.get("workers", [])
        if not isinstance(stats, dict) or not isinstance(payments, list):
            raise AdapterUnavailable("pool statistics are unavailable")
        if not isinstance(workers, list):
            raise AdapterUnavailable("pool workers are unavailable")

        pool_stats = {
            "chain": "PRL",
            "source": "herominers",
            "observedAt": observed_at,
            "unpaidAtomic": _atomic(stats.get("balance"), "pool balance"),
            "unconfirmedAtomic": _atomic(
                stats.get("unconfirmedBalance"), "pool unconfirmed balance"
            ),
            "reportedPaidAtomic": _atomic(stats.get("paid"), "pool paid"),
            "reportedPaidTodayAtomic": _atomic(
                stats.get("paid_today"), "pool paid today"
            ),
            "minimumPayoutAtomic": _atomic(
                stats.get("minPayoutEffective"), "minimum payout"
            ),
            "hashrate": _number_text(stats.get("hashrate"), "hashrate"),
            "hashrate24h": _number_text(stats.get("hashrate_24h"), "24h hashrate"),
            "lastShareAt": _integer(stats.get("lastShare"), "last share"),
            "networkHeight": _integer(stats.get("networkHeight"), "network height"),
            "workerCount": len(workers),
        }

        observations = []
        seen_txids = set()
        for value in payments:
            if not isinstance(value, str) or ":" not in value:
                continue
            payment = _PAYMENT_RE.match(value)
            if payment is None:
                raise AdapterUnavailable("invalid pool payment record")
            txid = payment.group("txid").lower()
            if txid in seen_txids:
                raise AdapterUnavailable("duplicate pool payment record")
            seen_txids.add(txid)
            observations.extend(self._observation(config, payment, observed_at))
        return {"observations": observations, "quotes": [], "poolStats": pool_stats}


def build_default_adapters(configs, environ=None):
    """只创建明确配置的适配器；未核验适配器必须显式标记且不可用。"""

    adapters = {}
    for config in configs:
        if config.get("chain") != "PRL":
            continue
        if config.get("adapter") == "herominers-prl":
            adapters["herominers-prl"] = HeroMinersPrlAdapter()
        elif config.get("adapter") == "kryptex-prl":
            adapters["kryptex-prl"] = KryptexPrlAdapter()
    return adapters
