#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import copy
import unittest

import payout_adapters


ADDRESS = "prl1pjs7mkkgnf57xyhnhp4f9crv2ujv058uv9nd0nekrdtku8xj2l64s7z9f7q"
TXID = "b34579f33b17fecabcde9b20da61f6b72b2d4bcb7385f1b258eff6fd6a558c5d"
OBSERVED_AT = 1795119600
POOL_URL = "https://pearl.herominers.com/api/stats_address?address=" + ADDRESS
CHAIN_URL = "https://blockbook.pearlresearch.ai/api/v2/tx/" + TXID


class HeroMinersPrlAdapterTests(unittest.TestCase):
    def setUp(self):
        self.responses = {
            POOL_URL: {
                "stats": {
                    "balance": "13903009",
                    "unconfirmedBalance": "6620100",
                    "paid": "100066414",
                    "paid_today": "100066414",
                    "minPayoutEffective": "100000000",
                    "hashrate": 60047995031607,
                    "hashrate_24h": 44871391024166.734,
                    "lastShare": "1795119419",
                    "networkHeight": 145666,
                },
                "payments": [TXID + ":100066414:363780", "1795085650"],
                "workers": [{"name": "sg4070laptop"}],
            },
            CHAIN_URL: {
                "txid": TXID,
                "blockHeight": 145473,
                "blockTime": 1795084982,
                "confirmations": 196,
                "vout": [
                    {"n": 0, "value": "107375591", "addresses": ["prl1other"]},
                    {"n": 570, "value": "100066414", "addresses": [ADDRESS]},
                ],
            },
        }

    def fetch_json(self, url):
        return copy.deepcopy(self.responses[url])

    def adapter(self):
        return payout_adapters.HeroMinersPrlAdapter(
            fetch_json=self.fetch_json,
            now=lambda: OBSERVED_AT,
        )

    def config(self):
        return {
            "chain": "PRL",
            "asset": "PRL",
            "network": "pearl-mainnet",
            "address": ADDRESS,
            "disclosure": "masked",
            "adapter": "herominers-prl",
            "precision": 8,
        }

    def test_pool_metrics_and_chain_verified_payment_stay_separate(self):
        result = self.adapter().collect(self.config())

        self.assertEqual(result["quotes"], [])
        self.assertEqual(result["poolStats"], {
            "chain": "PRL",
            "source": "herominers",
            "observedAt": OBSERVED_AT,
            "unpaidAtomic": "13903009",
            "unconfirmedAtomic": "6620100",
            "reportedPaidAtomic": "100066414",
            "reportedPaidTodayAtomic": "100066414",
            "minimumPayoutAtomic": "100000000",
            "hashrate": "60047995031607",
            "hashrate24h": "44871391024166.734",
            "lastShareAt": 1795119419,
            "networkHeight": 145666,
            "workerCount": 1,
        })
        self.assertEqual(len(result["observations"]), 1)
        observation = result["observations"][0]
        self.assertEqual(observation["chain"], "PRL")
        self.assertEqual(observation["asset"], "PRL")
        self.assertEqual(observation["txid"], TXID)
        self.assertEqual(observation["outputIndex"], "570")
        self.assertEqual(observation["amountAtomic"], 100066414)
        self.assertEqual(observation["precision"], 8)
        self.assertEqual(observation["blockHeight"], 145473)
        self.assertEqual(observation["blockTime"], 1795084982)
        self.assertEqual(observation["observedAt"], OBSERVED_AT)
        self.assertEqual(observation["confirmations"], 196)
        self.assertEqual(observation["status"], "finality")
        self.assertEqual(observation["finality"], "probabilistic")
        self.assertEqual(observation["category"], "pool")
        self.assertEqual(observation["verification"], "full")
        self.assertEqual(
            observation["evidence"]["url"],
            "https://explorer.pearlresearch.ai/tx/" + TXID + "?network=mainnet",
        )

    def test_low_confirmation_payment_is_pending_not_actual_receipt(self):
        self.responses[CHAIN_URL]["confirmations"] = 3
        result = self.adapter().collect(self.config())
        self.assertEqual(result["observations"][0]["status"], "pending")
        self.assertEqual(result["observations"][0]["finality"], "probabilistic")

    def test_pool_payment_without_matching_chain_output_is_rejected(self):
        self.responses[CHAIN_URL]["vout"][1]["value"] = "100066415"
        with self.assertRaises(payout_adapters.AdapterUnavailable):
            self.adapter().collect(self.config())

    def test_only_explicit_prl_configuration_builds_adapter(self):
        adapters = payout_adapters.build_default_adapters([self.config()], {})
        self.assertIsInstance(
            adapters["herominers-prl"], payout_adapters.HeroMinersPrlAdapter
        )
        kas = dict(self.config(), chain="KAS", asset="KAS", address="kaspa:public")
        self.assertEqual(payout_adapters.build_default_adapters([kas], {}), {})


if __name__ == "__main__":
    unittest.main()
