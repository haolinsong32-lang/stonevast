#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from commission import (
    RULE_VERSION,
    CommissionStore,
    ancestor_chain,
    split_net_output,
    tier_rate,
)


class CommissionRuleTests(unittest.TestCase):
    def test_tier_rates_use_integer_fractions_and_halve_after_l3(self):
        self.assertEqual((1, 20), tier_rate(1))
        self.assertEqual((3, 10), tier_rate(1, genesis=True))
        self.assertEqual((1, 50), tier_rate(2))
        self.assertEqual((1, 100), tier_rate(3))
        self.assertEqual((1, 200), tier_rate(4))
        self.assertEqual((1, 400), tier_rate(5))
        self.assertEqual((1, 800), tier_rate(6))

    def test_split_preserves_every_atomic_unit(self):
        ancestors = [
            {"uid": "sv_l1", "role": "user", "wallet": "iron-l1"},
            {"uid": "sv_l2", "role": "user", "wallet": "iron-l2"},
            {"uid": "sv_l3", "role": "user", "wallet": "iron-l3"},
            {"uid": "sv_l4", "role": "user", "wallet": "iron-l4"},
            {"uid": "sv_l5", "role": "user", "wallet": "iron-l5"},
            {"uid": "sv_l6", "role": "user", "wallet": "iron-l6"},
        ]
        result = split_net_output(1_000_000, ancestors, producer_uid="sv_miner")
        self.assertEqual(RULE_VERSION, result["ruleVersion"])
        self.assertEqual(
            [50_000, 20_000, 10_000, 5_000, 2_500, 1_250],
            [item["amountAtomic"] for item in result["allocations"]],
        )
        self.assertEqual(88_750, result["allocatedAtomic"])
        self.assertEqual(911_250, result["producerRetainedAtomic"])
        self.assertEqual(
            1_000_000,
            result["allocatedAtomic"] + result["producerRetainedAtomic"],
        )
        self.assertEqual("accrued_not_paid", result["allocations"][0]["paymentStatus"])

    def test_genesis_direct_rate_is_thirty_percent(self):
        result = split_net_output(
            1_000_000,
            [{"uid": "sv_genesis", "role": "genesis", "wallet": "iron-g"}],
            producer_uid="sv_miner",
        )
        self.assertEqual(300_000, result["allocatedAtomic"])
        self.assertEqual(700_000, result["producerRetainedAtomic"])

    def test_alpha_direct_and_deep_rates_are_capped_and_halving(self):
        self.assertEqual((7, 20), tier_rate(1, role="alpha"))
        self.assertEqual((3, 100), tier_rate(2, role="alpha"))
        self.assertEqual((3, 200), tier_rate(3, role="alpha"))
        self.assertEqual((3, 400), tier_rate(4, role="alpha"))
        result = split_net_output(
            1_000_000,
            [
                {"uid": "sv_alpha_l1", "role": "alpha", "wallet": "iron-a1"},
                {"uid": "sv_alpha_l2", "role": "alpha", "wallet": "iron-a2"},
            ],
            producer_uid="sv_miner",
        )
        self.assertEqual(
            [350_000, 30_000],
            [item["amountAtomic"] for item in result["allocations"]],
        )
        self.assertEqual(380_000, result["allocatedAtomic"])
        self.assertEqual(620_000, result["producerRetainedAtomic"])

    def test_rounding_remainder_stays_with_producer(self):
        result = split_net_output(
            1,
            [{"uid": "sv_l%d" % tier, "role": "user", "wallet": ""} for tier in range(1, 8)],
            producer_uid="sv_miner",
        )
        self.assertEqual(0, result["allocatedAtomic"])
        self.assertEqual(1, result["producerRetainedAtomic"])
        self.assertTrue(all(item["amountAtomic"] == 0 for item in result["allocations"]))
        self.assertEqual("address_required", result["allocations"][0]["paymentStatus"])

    def test_deep_chain_cannot_expand_total_liability(self):
        ancestors = [
            {"uid": "sv_l%d" % tier, "role": "user", "wallet": "iron"}
            for tier in range(1, 65)
        ]
        amount = 10 ** 15
        normal = split_net_output(amount, ancestors, producer_uid="sv_miner")
        self.assertLessEqual(normal["allocatedAtomic"], amount * 9 // 100)
        genesis = split_net_output(
            amount,
            [dict(ancestors[0], role="genesis")] + ancestors[1:],
            producer_uid="sv_miner",
        )
        self.assertLessEqual(genesis["allocatedAtomic"], amount * 34 // 100)

    def test_invalid_amount_and_duplicate_relationship_are_rejected(self):
        for amount in (-1, True, 1.5, "1.5"):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    split_net_output(amount, [], producer_uid="sv_miner")
        with self.assertRaises(ValueError):
            split_net_output(
                100,
                [{"uid": "sv_same"}, {"uid": "sv_same"}],
                producer_uid="sv_miner",
            )
        with self.assertRaises(ValueError):
            split_net_output(
                100,
                [{"uid": "sv_miner"}],
                producer_uid="sv_miner",
            )

    def test_ancestor_chain_returns_complete_relationship_and_rate_fields(self):
        users = {
            "sv_miner": {"uid": "sv_miner", "invited_by": "sv_parent"},
            "sv_parent": {
                "uid": "sv_parent",
                "invited_by": "sv_root",
                "invite_code": "N-PARENT",
                "role": "genesis",
                "wallet": "iron-parent",
                "prl_payout": {"address": "prl1-parent", "addressVersion": 2},
            },
            "sv_root": {
                "uid": "sv_root",
                "invited_by": "",
                "invite_code": "N-ROOT",
                "role": "alpha",
                "wallet": "iron-root",
            },
        }
        chain = ancestor_chain(users, "sv_miner")
        self.assertEqual(["sv_parent", "sv_root"], [item["uid"] for item in chain])
        self.assertEqual([1, 2], [item["tier"] for item in chain])
        self.assertEqual(
            {
                "uid", "tier", "invite_code", "role", "rate_paid",
                "rate_numerator", "rate_denominator", "commission_enabled",
                "wallet", "addressVersion",
            },
            set(chain[0]),
        )
        self.assertEqual((3, 10), (chain[0]["rate_numerator"], chain[0]["rate_denominator"]))
        self.assertEqual(0.3, chain[0]["rate_paid"])
        self.assertEqual("iron-parent", chain[0]["wallet"])
        self.assertEqual(2, chain[0]["addressVersion"])
        self.assertIsNone(chain[1]["addressVersion"])

    def test_ancestor_chain_strict_rejects_missing_cycle_and_broken_link(self):
        cycle = {
            "sv_miner": {"invited_by": "sv_parent"},
            "sv_parent": {"invited_by": "sv_miner"},
        }
        broken = {
            "sv_miner": {"invited_by": "sv_parent"},
            "sv_parent": {"invited_by": "sv_missing"},
        }
        for users, producer_uid in (({}, "sv_missing"), (cycle, "sv_miner"), (broken, "sv_miner")):
            with self.subTest(producer_uid=producer_uid, users=users):
                with self.assertRaises(ValueError):
                    ancestor_chain(users, producer_uid)

    def test_ancestor_chain_non_strict_preserves_page_stop_behavior(self):
        self.assertEqual([], ancestor_chain({}, "sv_missing", strict=False))
        broken = {
            "sv_miner": {"invited_by": "sv_parent"},
            "sv_parent": {"uid": "sv_parent", "invited_by": "sv_missing"},
        }
        self.assertEqual(
            ["sv_parent"],
            [item["uid"] for item in ancestor_chain(broken, "sv_miner", strict=False)],
        )
        cycle = {
            "sv_miner": {"invited_by": "sv_parent"},
            "sv_parent": {"uid": "sv_parent", "invited_by": "sv_miner"},
        }
        self.assertEqual(
            ["sv_parent"],
            [item["uid"] for item in ancestor_chain(cycle, "sv_miner", strict=False)],
        )


class CommissionStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CommissionStore(os.path.join(self.temp.name, "commission.db"))
        self.ancestors = [
            {"uid": "sv_l1", "role": "user", "wallet": "iron-l1"},
            {"uid": "sv_l2", "role": "user", "wallet": ""},
        ]

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def event(**changes):
        value = {
            "eventId": "IRON:tx-confirmed:0",
            "chain": "IRON",
            "asset": "IRON",
            "txid": "tx-confirmed",
            "amountAtomic": 1_000_000,
            "precision": 8,
            "status": "finality",
            "category": "pool",
            "verification": "full",
            "internal": False,
            "change": False,
        }
        value.update(changes)
        return value

    def test_settlement_is_idempotent_and_records_unpaid_entitlements(self):
        first = self.store.settle_event(
            self.event(), self.ancestors, producer_uid="sv_miner", observed_at=100
        )
        second = self.store.settle_event(
            self.event(), self.ancestors, producer_uid="sv_miner", observed_at=101
        )
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        entries = self.store.list_entries(self.event()["eventId"])
        self.assertEqual(3, len(entries))
        self.assertEqual(1_000_000, sum(item["amountAtomic"] for item in entries))
        self.assertEqual(50_000, entries[0]["amountAtomic"])
        self.assertEqual("accrued_not_paid", entries[0]["paymentStatus"])
        self.assertEqual("address_required", entries[1]["paymentStatus"])
        self.assertEqual(930_000, entries[-1]["amountAtomic"])
        self.assertEqual("retention", entries[-1]["entryKind"])
        self.assertTrue(all(item["paymentStatus"] != "paid" for item in entries))

    def test_settlement_freezes_event_evidence_and_address_version(self):
        event = self.event(
            eventId="PRL:prl-tx:7",
            chain="PRL",
            asset="PRL",
            txid="prl-tx",
            outputIndex="7",
        )
        ancestor = {
            "uid": "sv_l1",
            "role": "user",
            "wallet": "prl1-old",
            "addressVersion": 4,
        }
        self.store.settle_event(event, [ancestor], producer_uid="sv_miner", observed_at=100)
        self.store.settle_event(
            event,
            [dict(ancestor, wallet="prl1-new", addressVersion=5)],
            producer_uid="sv_miner",
            observed_at=101,
        )
        entries = self.store.list_entries(event["eventId"])
        first = entries[0]
        self.assertEqual("sv_miner", first["producerUid"])
        self.assertEqual("PRL", first["chain"])
        self.assertEqual("PRL", first["asset"])
        self.assertEqual("prl-tx", first["txid"])
        self.assertEqual("7", first["outputIndex"])
        self.assertEqual("prl1-old", first["wallet"])
        self.assertEqual(4, first["addressVersion"])
        self.assertEqual(100, first["updatedAt"])
        self.assertEqual(100, first["confirmedAt"])
        self.assertIsNone(first["paymentIntentId"])
        self.assertIsNone(first["paymentTxid"])
        self.assertIsNone(first["feeAtomic"])
        self.assertIsNone(first["recipientAmountAtomic"])
        self.assertTrue(all(item["producerUid"] == "sv_miner" for item in entries))

    def test_reserved_settlement_reorg_requires_manual_review_without_reversals(self):
        event_id = self.event()["eventId"]
        self.store.settle_event(
            self.event(), self.ancestors, producer_uid="sv_miner", observed_at=100
        )
        entry_id = self.store.list_entries(event_id)[0]["entryId"]
        connection = sqlite3.connect(self.store.path)
        try:
            connection.execute(
                """UPDATE commission_entries
                   SET payment_status = 'intent_reserved', payment_intent_id = 'intent-1'
                   WHERE entry_id = ?""",
                (entry_id,),
            )
            connection.commit()
        finally:
            connection.close()

        result = self.store.reverse_event(event_id, observed_at=200)
        self.assertTrue(result["manualReview"])
        self.assertFalse(result["created"])
        entries = self.store.list_entries(event_id)
        self.assertEqual(3, len(entries))
        self.assertFalse(any(item["entryKind"] == "reversal" for item in entries))
        self.assertTrue(all(item["paymentStatus"] == "manual_review" for item in entries))
        self.assertEqual("intent-1", entries[0]["paymentIntentId"])

    def test_reorg_appends_reversals_without_deleting_history(self):
        event_id = self.event()["eventId"]
        self.store.settle_event(
            self.event(), self.ancestors, producer_uid="sv_miner", observed_at=100
        )
        first = self.store.reverse_event(event_id, observed_at=200)
        second = self.store.reverse_event(event_id, observed_at=201)
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        entries = self.store.list_entries(event_id)
        self.assertEqual(6, len(entries))
        self.assertEqual(3, sum(item["entryKind"] == "reversal" for item in entries))
        self.assertEqual(0, sum(item["amountAtomic"] for item in entries))
        self.assertTrue(all(item["amountAtomic"] >= 0 for item in entries[:3]))
        self.assertTrue(all(item["amountAtomic"] <= 0 for item in entries[3:]))
        self.assertTrue(all(item["reversalOf"] for item in entries[3:]))

    def test_reversal_without_prior_settlement_is_a_noop(self):
        result = self.store.reverse_event("IRON:missing:0", observed_at=200)
        self.assertFalse(result["created"])
        self.assertEqual([], self.store.list_entries("IRON:missing:0"))

    def test_legacy_database_is_migrated_with_payment_evidence_columns(self):
        path = os.path.join(self.temp.name, "legacy-commission.db")
        connection = sqlite3.connect(path)
        try:
            connection.executescript(
                """
                CREATE TABLE commission_entries (
                    entry_id TEXT PRIMARY KEY,
                    rule_version TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    beneficiary_uid TEXT NOT NULL,
                    tier INTEGER NOT NULL,
                    entry_kind TEXT NOT NULL,
                    amount_atomic TEXT NOT NULL,
                    numerator TEXT,
                    denominator TEXT,
                    wallet TEXT NOT NULL,
                    payment_status TEXT NOT NULL,
                    reversal_of TEXT,
                    observed_at INTEGER NOT NULL,
                    UNIQUE(rule_version, event_id, beneficiary_uid, tier, entry_kind)
                );
                """
            )
            connection.commit()
        finally:
            connection.close()
        CommissionStore(path)
        connection = sqlite3.connect(path)
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(commission_entries)")}
        finally:
            connection.close()
        self.assertTrue({
            "producer_uid", "chain", "asset", "txid", "output_index",
            "address_version", "payment_intent_id", "payment_txid", "fee_atomic",
            "recipient_amount_atomic", "updated_at", "confirmed_at",
        }.issubset(columns))

    def test_unconfirmed_or_unverified_events_never_create_entitlements(self):
        invalid_events = [
            self.event(status="pending"),
            self.event(status="reorg"),
            self.event(verification="limited"),
            self.event(category="other"),
            self.event(internal=True),
            self.event(change=True),
            self.event(amountAtomic=0),
        ]
        for event in invalid_events:
            with self.subTest(event=event):
                with self.assertRaises(ValueError):
                    self.store.settle_event(
                        event, self.ancestors, producer_uid="sv_miner", observed_at=100
                    )
        self.assertEqual([], self.store.list_entries(self.event()["eventId"]))


if __name__ == "__main__":
    unittest.main()
