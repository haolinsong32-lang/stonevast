#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from commission_resolver import CommissionResolver


class CommissionResolverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.users_path = os.path.join(self.temp.name, "users.json")
        self.users = {
            "sv_miner": {"uid": "sv_miner", "invited_by": "sv_l1"},
            "sv_l1": {
                "uid": "sv_l1",
                "invited_by": "sv_l2",
                "invite_code": "N-L1",
                "role": "genesis",
                "wallet": "iron-l1",
                "prl_payout": {"address": "prl1-l1", "addressVersion": 3},
            },
            "sv_l2": {
                "uid": "sv_l2",
                "invited_by": "",
                "invite_code": "N-L2",
                "role": "user",
                "wallet": "iron-l2",
            },
        }
        self.save_users()

    def tearDown(self):
        self.temp.cleanup()

    def save_users(self):
        with open(self.users_path, "w", encoding="utf-8") as handle:
            json.dump(self.users, handle, ensure_ascii=False)

    def resolver(self):
        return CommissionResolver(self.temp.name)

    def test_prl_uses_only_versioned_prl_payout_address(self):
        relationship = self.resolver()({"chain": "PRL", "producerUid": "sv_miner"})
        self.assertEqual("sv_miner", relationship["producerUid"])
        self.assertEqual(["sv_l1", "sv_l2"], [item["uid"] for item in relationship["ancestors"]])
        first, second = relationship["ancestors"]
        self.assertEqual("prl1-l1", first["wallet"])
        self.assertEqual(3, first["addressVersion"])
        self.assertEqual("", second["wallet"])
        self.assertIsNone(second["addressVersion"])
        self.assertNotEqual(second["wallet"], self.users["sv_l2"]["wallet"])

    def test_other_chains_keep_legacy_wallet_fixture_behavior(self):
        relationship = self.resolver()({"chain": "IRON", "producerUid": "sv_miner"})
        self.assertEqual(
            ["iron-l1", "iron-l2"],
            [item["wallet"] for item in relationship["ancestors"]],
        )

    def test_missing_producer_uid_returns_none(self):
        for event in ({}, {"producerUid": None}, {"producerUid": ""}, {"producerUid": "  "}):
            with self.subTest(event=event):
                self.assertIsNone(self.resolver()(event))

    def test_non_string_producer_uid_is_rejected(self):
        with self.assertRaises(ValueError):
            self.resolver()({"chain": "PRL", "producerUid": 123})

    def test_users_read_failure_is_not_an_empty_relationship(self):
        os.remove(self.users_path)
        with self.assertRaises(OSError):
            self.resolver()({"chain": "PRL", "producerUid": "sv_miner"})

    def test_missing_producer_and_cycle_fail_closed(self):
        with self.assertRaises(ValueError):
            self.resolver()({"chain": "PRL", "producerUid": "sv_unknown"})
        self.users["sv_l2"]["invited_by"] = "sv_miner"
        self.save_users()
        with self.assertRaises(ValueError):
            self.resolver()({"chain": "PRL", "producerUid": "sv_miner"})


if __name__ == "__main__":
    unittest.main()
