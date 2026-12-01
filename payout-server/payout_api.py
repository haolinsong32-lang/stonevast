#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import re
import sqlite3
import time

from commission import RULE_VERSION, split_net_output


_DIGITS = re.compile(r"^[0-9]+$")


class PayoutApiError(Exception):
    def __init__(self, code):
        super(PayoutApiError, self).__init__(code)
        self.code = code


class UnavailablePrlRpc(object):
    available = False
    reason = "PRL_OFFICIAL_RPC_UNVERIFIED"

    def get_transaction(self, txid):
        raise PayoutApiError("prl_rpc_unavailable")


def _atomic_integer(value, name, minimum=0):
    if isinstance(value, bool):
        raise PayoutApiError("invalid_%s" % name)
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and _DIGITS.match(value):
        result = int(value)
    else:
        raise PayoutApiError("invalid_%s" % name)
    if result < minimum:
        raise PayoutApiError("invalid_%s" % name)
    return result


class PayoutApi(object):
    def __init__(self, store, now=None):
        self.store = store
        self.now = now or (lambda: int(time.time()))

    def _call(self, method, producer_uid, payload):
        try:
            return method(producer_uid, payload, int(self.now()))
        except PayoutApiError:
            raise
        except ValueError as error:
            code = str(error) if str(error).replace("_", "").isalnum() else "invalid_request"
            raise PayoutApiError(code)
        except sqlite3.IntegrityError:
            raise PayoutApiError("payment_conflict")

    def manifest(self, producer_uid):
        if not isinstance(producer_uid, str) or not producer_uid.strip():
            raise PayoutApiError("invalid_producer_uid")
        producer_uid = producer_uid.strip()
        grouped = {}
        for entry in self.store.list_producer_entries(producer_uid):
            grouped.setdefault(entry["eventId"], []).append(entry)

        events = []
        for event_id in sorted(grouped):
            rows = grouped[event_id]
            commissions = sorted(
                (row for row in rows if row["entryKind"] == "commission"),
                key=lambda row: row["tier"],
            )
            retentions = [row for row in rows if row["entryKind"] == "retention"]
            if not commissions or len(retentions) != 1:
                continue
            if any(row["entryKind"] == "reversal" for row in rows):
                continue
            if any(
                row["chain"] != "PRL"
                or row["asset"] != "PRL"
                or row["producerUid"] != producer_uid
                for row in rows
            ):
                continue
            if any(row["paymentStatus"] != "accrued_not_paid" for row in commissions):
                continue
            if any(
                row["beneficiaryRole"] not in ("user", "genesis", "alpha")
                or not row["wallet"]
                or row["addressVersion"] is None
                or row["addressVersion"] <= 0
                or row["numerator"] is None
                or row["denominator"] is None
                or row["amountAtomic"] < 0
                for row in commissions
            ):
                continue
            if [row["tier"] for row in commissions] != list(range(1, len(commissions) + 1)):
                continue
            if len({row["beneficiaryUid"] for row in commissions}) != len(commissions):
                continue
            if any(row["beneficiaryUid"] == producer_uid for row in commissions):
                continue
            retention_atomic = retentions[0]["amountAtomic"]
            if retention_atomic < 0:
                continue
            amount_atomic = retention_atomic + sum(
                row["amountAtomic"] for row in commissions
            )
            if amount_atomic <= 0:
                continue
            ancestors = [{
                "uid": row["beneficiaryUid"],
                "role": row["beneficiaryRole"],
                "tier": row["tier"],
                "numerator": str(row["numerator"]),
                "denominator": str(row["denominator"]),
                "address": row["wallet"],
                "addressVersion": str(row["addressVersion"]),
            } for row in commissions]
            try:
                split = split_net_output(amount_atomic, ancestors, producer_uid)
            except ValueError:
                continue
            if any(
                allocation["amountAtomic"] != row["amountAtomic"]
                or allocation["numerator"] != row["numerator"]
                or allocation["denominator"] != row["denominator"]
                for allocation, row in zip(split["allocations"], commissions)
            ):
                continue
            first = commissions[0]
            events.append({
                "eventId": event_id,
                "producerUid": producer_uid,
                "ruleVersion": RULE_VERSION,
                "chain": "PRL",
                "asset": "PRL",
                "txid": first["txid"],
                "outputIndex": first["outputIndex"],
                "status": "finality",
                "category": "pool",
                "verification": "full",
                "internal": False,
                "change": False,
                "amountAtomic": str(amount_atomic),
                "ancestors": ancestors,
                "entries": [{
                    "entryId": row["entryId"],
                    "eventId": event_id,
                    "beneficiaryUid": row["beneficiaryUid"],
                    "tier": row["tier"],
                    "entryKind": "commission",
                    "grossCommissionAtomic": str(row["amountAtomic"]),
                    "numerator": str(row["numerator"]),
                    "denominator": str(row["denominator"]),
                    "address": row["wallet"],
                    "addressVersion": str(row["addressVersion"]),
                } for row in commissions],
            })
        return {
            "producerUid": producer_uid,
            "ruleVersion": RULE_VERSION,
            "events": events,
        }

    def reserve_intent(self, producer_uid, payload):
        if not isinstance(payload, dict):
            raise PayoutApiError("invalid_request")
        return self._call(self.store.reserve_payment, producer_uid, payload)

    def report_signed(self, producer_uid, payload):
        if not isinstance(payload, dict):
            raise PayoutApiError("invalid_request")
        return self._call(self.store.sign_payment, producer_uid, payload)

    def report_observation(self, producer_uid, payload):
        if not isinstance(payload, dict):
            raise PayoutApiError("invalid_request")
        return self._call(self.store.observe_payment, producer_uid, payload)


def _non_change_output(transaction, address, amount_atomic):
    outputs = transaction.get("outputs")
    if not isinstance(outputs, list):
        return False
    public_outputs = [output for output in outputs if not output.get("change", False)]
    if len(public_outputs) != 1:
        return False
    output = public_outputs[0]
    try:
        output_amount = _atomic_integer(output.get("amountAtomic"), "output_amount")
    except (PayoutApiError, AttributeError):
        return False
    return output.get("address") == address and output_amount == amount_atomic


def confirm_independent_payments(store, rpc, required_confirmations, now=None):
    required_confirmations = _atomic_integer(
        required_confirmations, "required_confirmations", minimum=1
    )
    now = now or (lambda: int(time.time()))
    result = {"paid": [], "manualReview": [], "errors": []}
    for payment in store.list_pending_payments():
        intent_id = payment["intentId"]
        txid = payment["txid"]
        try:
            transaction = rpc.get_transaction(txid)
        except PayoutApiError as error:
            result["errors"].append({"intentId": intent_id, "code": error.code})
            continue
        except Exception:
            result["errors"].append({"intentId": intent_id, "code": "prl_rpc_unavailable"})
            continue
        if not isinstance(transaction, dict) or transaction.get("found") is not True:
            continue
        timestamp = int(now())
        if transaction.get("txid") not in (None, txid):
            if store.mark_payment_manual_review(intent_id, "txid_mismatch", timestamp):
                result["manualReview"].append(intent_id)
            continue
        try:
            confirmations = _atomic_integer(
                transaction.get("confirmations"), "confirmations"
            )
        except PayoutApiError:
            result["errors"].append({"intentId": intent_id, "code": "invalid_confirmations"})
            continue
        try:
            observed_status = store.record_independent_confirmations(
                intent_id, confirmations, timestamp
            )
        except ValueError as error:
            result["errors"].append({"intentId": intent_id, "code": str(error)})
            continue
        if observed_status == "manual_review":
            result["manualReview"].append(intent_id)
            continue
        chain_status = str(transaction.get("status", "")).lower()
        if chain_status in ("reorg", "reorged", "reverted") or transaction.get("reorged") is True:
            if store.mark_payment_manual_review(intent_id, "payment_reorg", timestamp):
                result["manualReview"].append(intent_id)
            continue

        finality = chain_status == "finality" and confirmations >= required_confirmations
        recipient_atomic = int(payment["recipientAmountAtomic"])
        valid_output = _non_change_output(transaction, payment["address"], recipient_atomic)
        if not valid_output and (finality or transaction.get("outputs") is not None):
            if store.mark_payment_manual_review(intent_id, "recipient_output_mismatch", timestamp):
                result["manualReview"].append(intent_id)
            continue
        if finality and valid_output and store.mark_payment_paid(
            intent_id, txid, confirmations, timestamp
        ):
            result["paid"].append(intent_id)
    return result
