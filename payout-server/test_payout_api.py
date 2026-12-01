#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from commission import RULE_VERSION, CommissionStore
from payout_api import (
    PayoutApi,
    PayoutApiError,
    UnavailablePrlRpc,
    confirm_independent_payments,
)


class FakePrlRpc(object):
    def __init__(self):
        self.transactions = {}
        self.calls = []

    def get_transaction(self, txid):
        self.calls.append(txid)
        return self.transactions.get(txid, {"found": False})


class PayoutApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = CommissionStore(os.path.join(self.temp.name, "commission.db"))
        self.now = 1000
        self.api = PayoutApi(self.store, now=lambda: self.now)
        self.event = {
            "eventId": "PRL:source-tx:0",
            "chain": "PRL",
            "asset": "PRL",
            "txid": "source-tx",
            "outputIndex": "0",
            "amountAtomic": 100000,
            "status": "finality",
            "category": "pool",
            "verification": "full",
            "internal": False,
            "change": False,
            "producerUid": "sv_miner",
        }
        self.ancestors = [{
            "uid": "sv_parent",
            "role": "user",
            "wallet": "prl1-parent",
            "addressVersion": 3,
        }]
        self.store.settle_event(
            self.event, self.ancestors, producer_uid="sv_miner", observed_at=100
        )
        self.entry = self.store.list_entries(self.event["eventId"])[0]

    def tearDown(self):
        self.temp.cleanup()

    def intent_payload(self, **changes):
        value = {
            "intentId": "intent-1",
            "beneficiaryUid": "sv_parent",
            "address": "prl1-parent",
            "addressVersion": "3",
            "grossAtomic": "5000",
            "entries": [{
                "entryId": self.entry["entryId"],
                "addressVersion": "3",
                "amountAtomic": "5000",
            }],
        }
        value.update(changes)
        return value

    def signed_payload(self, **changes):
        value = self.intent_payload()
        value.update({
            "txid": "payment-tx-1",
            "feeAtomic": "100",
            "recipientAmountAtomic": "4900",
            "expectedRecipient": {
                "address": "prl1-parent",
                "amountAtomic": "4900",
            },
        })
        value.pop("entries", None)
        value["entries"] = [{
            "entryId": self.entry["entryId"], "addressVersion": "3",
        }]
        value.update(changes)
        return value

    def reserve(self):
        return self.api.reserve_intent("sv_miner", self.intent_payload())

    def sign(self):
        self.reserve()
        return self.api.report_signed("sv_miner", self.signed_payload())

    def test_manifest_contains_event_ancestor_and_frozen_entry_snapshots(self):
        result = self.api.manifest("sv_miner")
        self.assertEqual(RULE_VERSION, result["ruleVersion"])
        self.assertEqual("sv_miner", result["producerUid"])
        self.assertEqual(1, len(result["events"]))
        event = result["events"][0]
        self.assertEqual("finality", event["status"])
        self.assertEqual("pool", event["category"])
        self.assertEqual("full", event["verification"])
        self.assertEqual("100000", event["amountAtomic"])
        self.assertEqual("sv_parent", event["ancestors"][0]["uid"])
        self.assertEqual(1, event["ancestors"][0]["tier"])
        self.assertEqual("1", event["ancestors"][0]["numerator"])
        self.assertEqual("20", event["ancestors"][0]["denominator"])
        entry = event["entries"][0]
        self.assertEqual(self.entry["entryId"], entry["entryId"])
        self.assertEqual("5000", entry["grossCommissionAtomic"])
        self.assertEqual("prl1-parent", entry["address"])
        self.assertEqual("3", entry["addressVersion"])
        self.assertFalse(any(item["entryKind"] == "retention" for item in event["entries"]))
        self.assertEqual([], self.api.manifest("sv_other")["events"])

    def test_manifest_excludes_missing_address_reserved_reversed_and_non_prl_entries(self):
        self.reserve()
        self.assertEqual([], self.api.manifest("sv_miner")["events"])
        other_event = dict(self.event, eventId="PRL:source-tx-2:0", txid="source-tx-2")
        self.store.settle_event(
            other_event,
            [dict(self.ancestors[0], wallet="", addressVersion=None)],
            producer_uid="sv_miner",
            observed_at=101,
        )
        self.store.settle_event(
            dict(other_event, eventId="IRON:source-tx-3:0", chain="IRON", asset="IRON"),
            self.ancestors,
            producer_uid="sv_miner",
            observed_at=102,
        )
        self.assertEqual([], self.api.manifest("sv_miner")["events"])

    def test_reservation_is_atomic_idempotent_and_validates_every_entry(self):
        first = self.reserve()
        second = self.reserve()
        self.assertTrue(first["allowed"])
        self.assertEqual(first, second)
        self.assertEqual("intent_reserved", self.store.list_entries(
            self.event["eventId"]
        )[0]["paymentStatus"])

        other_event = dict(self.event, eventId="PRL:source-tx-4:0", txid="source-tx-4")
        self.store.settle_event(
            other_event, self.ancestors, producer_uid="sv_miner", observed_at=103
        )
        other_entry = self.store.list_entries(other_event["eventId"])[0]
        for changes in (
            {"grossAtomic": "5001"},
            {"address": "prl1-other"},
            {"addressVersion": "4"},
            {"beneficiaryUid": "sv_other"},
            {"entries": [{"entryId": other_entry["entryId"], "addressVersion": "3", "amountAtomic": "5000"}]},
            {"entries": []},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(PayoutApiError):
                    self.api.reserve_intent("sv_miner", self.intent_payload(**changes))

    def test_same_intent_cannot_be_reused_for_another_payment(self):
        self.reserve()
        other_event = dict(self.event, eventId="PRL:source-tx-5:0", txid="source-tx-5")
        self.store.settle_event(
            other_event, self.ancestors, producer_uid="sv_miner", observed_at=104
        )
        entry = self.store.list_entries(other_event["eventId"])[0]
        with self.assertRaises(PayoutApiError) as caught:
            self.api.reserve_intent("sv_miner", self.intent_payload(entries=[{
                "entryId": entry["entryId"], "addressVersion": "3", "amountAtomic": "5000",
            }]))
        self.assertEqual("intent_conflict", caught.exception.code)

    def test_signed_binding_is_idempotent_and_txid_is_unique(self):
        result = self.sign()
        self.assertEqual("signed", result["status"])
        self.assertEqual(result, self.api.report_signed("sv_miner", self.signed_payload()))
        entry = self.store.list_entries(self.event["eventId"])[0]
        self.assertEqual("payment-tx-1", entry["paymentTxid"])
        self.assertEqual(100, entry["feeAtomic"])
        self.assertEqual(4900, entry["recipientAmountAtomic"])
        self.assertEqual("signed", entry["paymentStatus"])

        other_event = dict(self.event, eventId="PRL:source-tx-6:0", txid="source-tx-6")
        self.store.settle_event(
            other_event, self.ancestors, producer_uid="sv_miner", observed_at=105
        )
        other_entry = self.store.list_entries(other_event["eventId"])[0]
        self.api.reserve_intent("sv_miner", self.intent_payload(
            intentId="intent-2",
            entries=[{"entryId": other_entry["entryId"], "addressVersion": "3", "amountAtomic": "5000"}],
        ))
        with self.assertRaises(PayoutApiError) as caught:
            self.api.report_signed("sv_miner", self.signed_payload(
                intentId="intent-2",
                entries=[{"entryId": other_entry["entryId"], "addressVersion": "3"}],
            ))
        self.assertEqual("txid_conflict", caught.exception.code)

    def test_signed_rejects_wrong_recipient_amount_fee_or_immutable_entry(self):
        self.reserve()
        for changes in (
            {"feeAtomic": "5000"},
            {"recipientAmountAtomic": "4901"},
            {"expectedRecipient": {"address": "prl1-other", "amountAtomic": "4900"}},
            {"expectedRecipient": {"address": "prl1-parent", "amountAtomic": "5000"}},
            {"address": "prl1-other"},
            {"grossAtomic": "4999"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(PayoutApiError):
                    self.api.report_signed("sv_miner", self.signed_payload(**changes))
        self.assertIsNone(self.store.list_entries(self.event["eventId"])[0]["paymentTxid"])

    def test_node_observation_never_marks_paid(self):
        self.sign()
        result = self.api.report_observation("sv_miner", {
            "intentId": "intent-1",
            "txid": "payment-tx-1",
            "status": "confirmed",
            "confirmations": 100,
            "reason": "node local view",
        })
        self.assertTrue(result["accepted"])
        self.assertEqual("confirming", result["status"])
        entry = self.store.list_entries(self.event["eventId"])[0]
        self.assertNotEqual("paid", entry["paymentStatus"])
        self.assertEqual("confirming", entry["paymentStatus"])
        observations = self.store.list_payment_observations("intent-1")
        self.assertEqual(1, len(observations))
        self.assertNotIn("nodeToken", json.dumps(observations))

    def test_independent_rpc_alone_can_mark_paid_after_finality(self):
        self.sign()
        rpc = FakePrlRpc()
        rpc.transactions["payment-tx-1"] = {
            "found": True,
            "txid": "payment-tx-1",
            "status": "finality",
            "confirmations": 10,
            "outputs": [{"address": "prl1-parent", "amountAtomic": "4900", "change": False}],
        }
        result = confirm_independent_payments(
            self.store, rpc, required_confirmations=10, now=lambda: 1200
        )
        self.assertEqual(["intent-1"], result["paid"])
        entry = self.store.list_entries(self.event["eventId"])[0]
        self.assertEqual("paid", entry["paymentStatus"])
        self.assertEqual(1200, entry["confirmedAt"])

    def assert_bad_output_requires_manual_review(self, output):
        self.sign()
        rpc = FakePrlRpc()
        rpc.transactions["payment-tx-1"] = {
            "found": True, "txid": "payment-tx-1", "status": "finality",
            "confirmations": 10, "outputs": [output],
        }
        result = confirm_independent_payments(
            self.store, rpc, required_confirmations=10, now=lambda: 1200
        )
        self.assertEqual(["intent-1"], result["manualReview"])
        self.assertEqual("manual_review", self.store.list_entries(
            self.event["eventId"]
        )[0]["paymentStatus"])

    def test_wrong_recipient_address_requires_manual_review(self):
        self.assert_bad_output_requires_manual_review(
            {"address": "prl1-other", "amountAtomic": "4900"}
        )

    def test_wrong_recipient_amount_requires_manual_review(self):
        self.assert_bad_output_requires_manual_review(
            {"address": "prl1-parent", "amountAtomic": "4899"}
        )

    def test_confirmation_shortfall_reorg_and_unavailable_rpc_fail_closed(self):
        self.sign()
        rpc = FakePrlRpc()
        rpc.transactions["payment-tx-1"] = {
            "found": True, "txid": "payment-tx-1", "status": "pending",
            "confirmations": 9,
            "outputs": [{"address": "prl1-parent", "amountAtomic": "4900"}],
        }
        confirm_independent_payments(self.store, rpc, 10, now=lambda: 1100)
        self.assertNotEqual("paid", self.store.list_entries(self.event["eventId"])[0]["paymentStatus"])
        rpc.transactions["payment-tx-1"]["confirmations"] = 8
        result = confirm_independent_payments(self.store, rpc, 10, now=lambda: 1101)
        self.assertEqual(["intent-1"], result["manualReview"])
        self.assertEqual("manual_review", self.store.list_entries(self.event["eventId"])[0]["paymentStatus"])

    def test_real_rpc_is_explicitly_unavailable(self):
        with self.assertRaises(PayoutApiError) as caught:
            UnavailablePrlRpc().get_transaction("payment-tx-1")
        self.assertEqual("prl_rpc_unavailable", caught.exception.code)


if __name__ == "__main__":
    unittest.main()
