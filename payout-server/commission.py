#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import hashlib
import json
import os
import re
import sqlite3
import threading


RULE_VERSION = "infinite-halving-v2-alpha"
_DIGITS = re.compile(r"^[0-9]+$")
_MANUAL_REVIEW_STATUSES = {
    "reserved", "intent_reserved", "signed", "broadcast", "confirming",
    "paid", "manual_review",
}


def _integer(value, name, minimum=0):
    if isinstance(value, bool):
        raise ValueError("%s must be an integer" % name)
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and _DIGITS.match(value):
        result = int(value)
    else:
        raise ValueError("%s must be an integer" % name)
    if result < minimum:
        raise ValueError("%s is out of range" % name)
    return result


def _required_text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("%s is required" % name)
    return value.strip()


def tier_rate(tier, genesis=False, role=None):
    tier = _integer(tier, "tier", minimum=1)
    if role is None:
        role = "genesis" if genesis else "user"
    if role == "alpha":
        if tier == 1:
            return (7, 20)
        return (3, 100 * 2 ** (tier - 2))
    if tier == 1:
        return (3, 10) if role == "genesis" else (1, 20)
    if tier == 2:
        return (1, 50)
    return (1, 100 * 2 ** (tier - 3))


def ancestor_chain(users, producer_uid, strict=True):
    if not isinstance(users, dict):
        raise ValueError("users must be an object")
    producer_uid = _required_text(producer_uid, "producerUid")
    if producer_uid not in users:
        if strict:
            raise ValueError("producer user is missing")
        return []

    chain = []
    current = users[producer_uid].get("invited_by", "")
    seen = {producer_uid}
    tier = 1
    while current:
        if not isinstance(current, str):
            if strict:
                raise ValueError("invited_by must be a string")
            break
        current = current.strip()
        if not current:
            break
        if current in seen:
            if strict:
                raise ValueError("ancestor relationship cycle detected")
            break
        seen.add(current)
        parent = users.get(current)
        if not isinstance(parent, dict):
            if strict:
                raise ValueError("ancestor relationship is broken")
            break
        numerator, denominator = tier_rate(tier, role=parent.get("role", "user"))
        payout = parent.get("prl_payout")
        address_version = None
        if isinstance(payout, dict):
            try:
                address_version = _integer(
                    payout.get("addressVersion"), "addressVersion", minimum=1
                )
            except ValueError:
                address_version = None
        chain.append({
            "tier": tier,
            "uid": current,
            "invite_code": parent.get("invite_code", ""),
            "role": parent.get("role", "user"),
            "rate_paid": numerator / denominator,
            "rate_numerator": numerator,
            "rate_denominator": denominator,
            "commission_enabled": True,
            "wallet": parent.get("wallet", "") or "",
            "addressVersion": address_version,
        })
        current = parent.get("invited_by", "")
        tier += 1
    return chain


def split_net_output(amount_atomic, ancestors, producer_uid):
    amount = _integer(amount_atomic, "amountAtomic")
    producer_uid = _required_text(producer_uid, "producerUid")
    if not isinstance(ancestors, (list, tuple)):
        raise ValueError("ancestors must be a list")

    allocations = []
    allocated = 0
    seen = {producer_uid}
    for tier, ancestor in enumerate(ancestors, 1):
        if not isinstance(ancestor, dict):
            raise ValueError("ancestor must be an object")
        uid = _required_text(ancestor.get("uid"), "ancestor.uid")
        if uid in seen:
            raise ValueError("duplicate ancestor or producer relationship")
        seen.add(uid)
        wallet = ancestor.get("wallet", "")
        if not isinstance(wallet, str):
            raise ValueError("ancestor.wallet must be a string")
        wallet = wallet.strip()
        numerator, denominator = tier_rate(
            tier, role=ancestor.get("role", "user")
        )
        share = amount * numerator // denominator
        allocated += share
        allocations.append(
            {
                "tier": tier,
                "beneficiaryUid": uid,
                "role": ancestor.get("role", "user"),
                "wallet": wallet,
                "addressVersion": ancestor.get("addressVersion"),
                "numerator": numerator,
                "denominator": denominator,
                "amountAtomic": share,
                "entryKind": "commission",
                "paymentStatus": "accrued_not_paid" if wallet else "address_required",
            }
        )

    return {
        "ruleVersion": RULE_VERSION,
        "netOutputAtomic": amount,
        "allocatedAtomic": allocated,
        "producerRetainedAtomic": amount - allocated,
        "allocations": allocations,
    }


class CommissionStore(object):
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self):
        with self._lock:
            connection = self._connect()
            try:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS commission_entries (
                        entry_id TEXT PRIMARY KEY,
                        rule_version TEXT NOT NULL,
                        event_id TEXT NOT NULL,
                        beneficiary_uid TEXT NOT NULL,
                        beneficiary_role TEXT,
                        tier INTEGER NOT NULL,
                        entry_kind TEXT NOT NULL,
                        amount_atomic TEXT NOT NULL,
                        numerator TEXT,
                        denominator TEXT,
                        wallet TEXT NOT NULL,
                        payment_status TEXT NOT NULL,
                        reversal_of TEXT,
                        observed_at INTEGER NOT NULL,
                        producer_uid TEXT,
                        chain TEXT,
                        asset TEXT,
                        txid TEXT,
                        output_index TEXT,
                        address_version INTEGER,
                        payment_intent_id TEXT,
                        payment_txid TEXT,
                        fee_atomic TEXT,
                        recipient_amount_atomic TEXT,
                        updated_at INTEGER,
                        confirmed_at INTEGER,
                        UNIQUE(rule_version, event_id, beneficiary_uid, tier, entry_kind)
                    );
                    CREATE INDEX IF NOT EXISTS commission_entries_event_idx
                        ON commission_entries(event_id);
                    CREATE TABLE IF NOT EXISTS payment_intents (
                        intent_id TEXT PRIMARY KEY,
                        producer_uid TEXT NOT NULL,
                        beneficiary_uid TEXT NOT NULL,
                        address TEXT NOT NULL,
                        address_version INTEGER NOT NULL,
                        gross_atomic TEXT NOT NULL,
                        payment_txid TEXT UNIQUE,
                        fee_atomic TEXT,
                        recipient_amount_atomic TEXT,
                        status TEXT NOT NULL,
                        node_status TEXT,
                        node_confirmations INTEGER,
                        independent_confirmations INTEGER,
                        review_reason TEXT,
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL,
                        confirmed_at INTEGER
                    );
                    CREATE TABLE IF NOT EXISTS payment_intent_entries (
                        intent_id TEXT NOT NULL,
                        entry_id TEXT NOT NULL UNIQUE,
                        address_version INTEGER NOT NULL,
                        amount_atomic TEXT NOT NULL,
                        PRIMARY KEY(intent_id, entry_id),
                        FOREIGN KEY(intent_id) REFERENCES payment_intents(intent_id),
                        FOREIGN KEY(entry_id) REFERENCES commission_entries(entry_id)
                    );
                    CREATE TABLE IF NOT EXISTS payment_observations (
                        observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        intent_id TEXT NOT NULL,
                        payment_txid TEXT NOT NULL,
                        node_status TEXT NOT NULL,
                        confirmations INTEGER NOT NULL,
                        reason TEXT,
                        observed_at INTEGER NOT NULL,
                        FOREIGN KEY(intent_id) REFERENCES payment_intents(intent_id)
                    );
                    CREATE INDEX IF NOT EXISTS payment_intents_status_idx
                        ON payment_intents(status);
                    """
                )
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(commission_entries)")
                }
                for name, definition in (
                    ("producer_uid", "TEXT"),
                    ("beneficiary_role", "TEXT"),
                    ("chain", "TEXT"),
                    ("asset", "TEXT"),
                    ("txid", "TEXT"),
                    ("output_index", "TEXT"),
                    ("address_version", "INTEGER"),
                    ("payment_intent_id", "TEXT"),
                    ("payment_txid", "TEXT"),
                    ("fee_atomic", "TEXT"),
                    ("recipient_amount_atomic", "TEXT"),
                    ("updated_at", "INTEGER"),
                    ("confirmed_at", "INTEGER"),
                ):
                    if name not in columns:
                        connection.execute(
                            "ALTER TABLE commission_entries ADD COLUMN %s %s"
                            % (name, definition)
                        )
                connection.commit()
            finally:
                connection.close()

    @staticmethod
    def _entry_id(rule_version, event_id, uid, tier, entry_kind):
        key = json.dumps(
            [rule_version, event_id, uid, tier, entry_kind],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(key).hexdigest()

    @classmethod
    def _insert_entry(
        cls, connection, event_id, item, observed_at, reversal_of=None,
        event=None, producer_uid=None,
    ):
        entry_id = cls._entry_id(
            RULE_VERSION, event_id, item["beneficiaryUid"], item["tier"], item["entryKind"]
        )
        event = event or {}
        output_index = event.get("outputIndex")
        if output_index is not None:
            output_index = str(_integer(output_index, "outputIndex"))
        address_version = item.get("addressVersion")
        if address_version is not None:
            address_version = _integer(address_version, "addressVersion", minimum=1)
        fee_atomic = item.get("feeAtomic")
        recipient_amount_atomic = item.get("recipientAmountAtomic")
        if fee_atomic is not None:
            fee_atomic = str(_integer(fee_atomic, "feeAtomic"))
        if recipient_amount_atomic is not None:
            recipient_amount_atomic = str(_integer(
                recipient_amount_atomic, "recipientAmountAtomic"
            ))
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO commission_entries (
                entry_id, rule_version, event_id, beneficiary_uid, beneficiary_role,
                tier, entry_kind, amount_atomic, numerator, denominator, wallet,
                payment_status, reversal_of, observed_at, producer_uid, chain,
                asset, txid, output_index, address_version, payment_intent_id,
                payment_txid, fee_atomic, recipient_amount_atomic, updated_at,
                confirmed_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                entry_id,
                RULE_VERSION,
                event_id,
                item["beneficiaryUid"],
                item.get("role"),
                item["tier"],
                item["entryKind"],
                str(item["amountAtomic"]),
                str(item.get("numerator", "")),
                str(item.get("denominator", "")),
                item.get("wallet", ""),
                item["paymentStatus"],
                reversal_of,
                observed_at,
                producer_uid,
                event.get("chain"),
                event.get("asset"),
                event.get("txid"),
                output_index,
                address_version,
                item.get("paymentIntentId"),
                item.get("paymentTxid"),
                fee_atomic,
                recipient_amount_atomic,
                observed_at,
                observed_at if reversal_of is None else None,
            ),
        )
        return cursor.rowcount == 1

    @staticmethod
    def _validate_event(event):
        if not isinstance(event, dict):
            raise ValueError("event must be an object")
        event_id = _required_text(event.get("eventId"), "eventId")
        if event.get("status") != "finality":
            raise ValueError("only finality events can be settled")
        if event.get("category") != "pool":
            raise ValueError("only pool output can be settled")
        if event.get("verification") != "full":
            raise ValueError("only fully verified events can be settled")
        if event.get("internal") is not False or event.get("change") is not False:
            raise ValueError("internal or change events cannot be settled")
        if _integer(event.get("amountAtomic"), "amountAtomic") <= 0:
            raise ValueError("amountAtomic must be positive")
        return event_id

    def settle_event(self, event, ancestors, producer_uid, observed_at):
        event_id = self._validate_event(event)
        producer_uid = _required_text(producer_uid, "producerUid")
        event_producer_uid = event.get("producerUid")
        if event_producer_uid is not None and _required_text(
            event_producer_uid, "event.producerUid"
        ) != producer_uid:
            raise ValueError("conflicting producer attribution for event")
        observed_at = _integer(observed_at, "observedAt")
        split = split_net_output(event["amountAtomic"], ancestors, producer_uid)
        entries = list(split["allocations"])
        entries.append(
            {
                "tier": 0,
                "beneficiaryUid": producer_uid,
                "wallet": "",
                "numerator": split["producerRetainedAtomic"],
                "denominator": split["netOutputAtomic"],
                "amountAtomic": split["producerRetainedAtomic"],
                "entryKind": "retention",
                "paymentStatus": "accrued_not_paid",
            }
        )

        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    """SELECT producer_uid FROM commission_entries
                       WHERE event_id = ? AND producer_uid IS NOT NULL LIMIT 1""",
                    (event_id,),
                ).fetchone()
                if existing is not None and existing["producer_uid"] != producer_uid:
                    raise ValueError("conflicting producer attribution for event")
                created = False
                for item in entries:
                    created = self._insert_entry(
                        connection,
                        event_id,
                        item,
                        observed_at,
                        event=event,
                        producer_uid=producer_uid,
                    ) or created
                connection.commit()
                return {
                    "created": created,
                    "ruleVersion": RULE_VERSION,
                    "entryCount": len(entries) if created else 0,
                }
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def reverse_event(self, event_id, observed_at):
        event_id = _required_text(event_id, "eventId")
        observed_at = _integer(observed_at, "observedAt")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                originals = connection.execute(
                    """
                    SELECT * FROM commission_entries
                    WHERE event_id = ? AND entry_kind != 'reversal'
                    ORDER BY rowid
                    """,
                    (event_id,),
                ).fetchall()
                if not originals:
                    connection.commit()
                    return {"created": False, "entryCount": 0}
                protected = any(
                    row["payment_status"] in _MANUAL_REVIEW_STATUSES
                    or row["payment_intent_id"]
                    or row["payment_txid"]
                    for row in originals
                )
                if protected:
                    connection.execute(
                        """UPDATE commission_entries
                           SET payment_status = 'manual_review', updated_at = ?
                           WHERE event_id = ? AND entry_kind != 'reversal'""",
                        (observed_at, event_id),
                    )
                    connection.commit()
                    return {
                        "created": False,
                        "entryCount": 0,
                        "manualReview": True,
                    }
                existing = connection.execute(
                    """
                    SELECT 1 FROM commission_entries
                    WHERE event_id = ? AND entry_kind = 'reversal' LIMIT 1
                    """,
                    (event_id,),
                ).fetchone()
                if existing:
                    connection.commit()
                    return {"created": False, "entryCount": 0}

                created = 0
                for row in originals:
                    item = {
                        "tier": row["tier"],
                        "beneficiaryUid": row["beneficiary_uid"],
                        "role": row["beneficiary_role"],
                        "wallet": row["wallet"],
                        "numerator": row["numerator"],
                        "denominator": row["denominator"],
                        "amountAtomic": -int(row["amount_atomic"]),
                        "entryKind": "reversal",
                        "paymentStatus": row["payment_status"],
                        "addressVersion": row["address_version"],
                    }
                    created += int(
                        self._insert_entry(
                            connection,
                            event_id,
                            item,
                            observed_at,
                            reversal_of=row["entry_id"],
                            event={
                                "chain": row["chain"],
                                "asset": row["asset"],
                                "txid": row["txid"],
                                "outputIndex": row["output_index"],
                            },
                            producer_uid=row["producer_uid"],
                        )
                    )
                connection.commit()
                return {"created": created > 0, "entryCount": created}
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    @staticmethod
    def _serialize_entry(row):
        return {
            "entryId": row["entry_id"],
            "ruleVersion": row["rule_version"],
            "eventId": row["event_id"],
            "beneficiaryUid": row["beneficiary_uid"],
            "beneficiaryRole": row["beneficiary_role"],
            "tier": row["tier"],
            "entryKind": row["entry_kind"],
            "amountAtomic": int(row["amount_atomic"]),
            "numerator": int(row["numerator"]) if row["numerator"] else None,
            "denominator": int(row["denominator"]) if row["denominator"] else None,
            "wallet": row["wallet"],
            "paymentStatus": row["payment_status"],
            "reversalOf": row["reversal_of"],
            "observedAt": row["observed_at"],
            "producerUid": row["producer_uid"],
            "chain": row["chain"],
            "asset": row["asset"],
            "txid": row["txid"],
            "outputIndex": row["output_index"],
            "addressVersion": row["address_version"],
            "paymentIntentId": row["payment_intent_id"],
            "paymentTxid": row["payment_txid"],
            "feeAtomic": (
                int(row["fee_atomic"]) if row["fee_atomic"] is not None else None
            ),
            "recipientAmountAtomic": (
                int(row["recipient_amount_atomic"])
                if row["recipient_amount_atomic"] is not None else None
            ),
            "updatedAt": row["updated_at"],
            "confirmedAt": row["confirmed_at"],
        }

    def list_entries(self, event_id):
        event_id = _required_text(event_id, "eventId")
        with self._lock:
            connection = self._connect()
            try:
                rows = connection.execute(
                    "SELECT * FROM commission_entries WHERE event_id = ? ORDER BY rowid",
                    (event_id,),
                ).fetchall()
            finally:
                connection.close()
        return [self._serialize_entry(row) for row in rows]

    def list_producer_entries(self, producer_uid):
        producer_uid = _required_text(producer_uid, "producerUid")
        with self._lock:
            connection = self._connect()
            try:
                rows = connection.execute(
                    """SELECT * FROM commission_entries
                       WHERE producer_uid = ? ORDER BY event_id, tier, rowid""",
                    (producer_uid,),
                ).fetchall()
            finally:
                connection.close()
        return [self._serialize_entry(row) for row in rows]

    @staticmethod
    def _payment_snapshot(connection, intent_id):
        row = connection.execute(
            "SELECT * FROM payment_intents WHERE intent_id = ?", (intent_id,)
        ).fetchone()
        if row is None:
            return None
        entries = connection.execute(
            """SELECT entry_id, address_version, amount_atomic
               FROM payment_intent_entries WHERE intent_id = ? ORDER BY entry_id""",
            (intent_id,),
        ).fetchall()
        return {
            "intentId": row["intent_id"],
            "producerUid": row["producer_uid"],
            "beneficiaryUid": row["beneficiary_uid"],
            "address": row["address"],
            "addressVersion": row["address_version"],
            "grossAtomic": row["gross_atomic"],
            "txid": row["payment_txid"],
            "feeAtomic": row["fee_atomic"],
            "recipientAmountAtomic": row["recipient_amount_atomic"],
            "status": row["status"],
            "allowed": row["status"] == "intent_reserved",
            "reserved": row["status"] == "intent_reserved",
            "independentConfirmations": row["independent_confirmations"],
            "reviewReason": row["review_reason"],
            "entries": [{
                "entryId": item["entry_id"],
                "addressVersion": item["address_version"],
                "amountAtomic": item["amount_atomic"],
            } for item in entries],
        }

    @staticmethod
    def _event_snapshot_complete(connection, event_id):
        rows = connection.execute(
            "SELECT * FROM commission_entries WHERE event_id = ?", (event_id,)
        ).fetchall()
        commissions = [row for row in rows if row["entry_kind"] == "commission"]
        if not rows or not commissions or any(
            row["entry_kind"] == "reversal" for row in rows
        ):
            return False
        if not any(row["entry_kind"] == "retention" for row in rows):
            return False
        return all(
            row["chain"] == "PRL"
            and row["asset"] == "PRL"
            and row["beneficiary_role"] in ("user", "genesis", "alpha")
            and row["wallet"]
            and row["address_version"] is not None
            and row["address_version"] > 0
            and row["numerator"]
            and row["denominator"]
            for row in commissions
        )

    def reserve_payment(self, producer_uid, payload, observed_at):
        producer_uid = _required_text(producer_uid, "producerUid")
        observed_at = _integer(observed_at, "observedAt")
        intent_id = _required_text(payload.get("intentId"), "intentId")
        beneficiary_uid = _required_text(
            payload.get("beneficiaryUid"), "beneficiaryUid"
        )
        address = _required_text(payload.get("address"), "address")
        address_version = _integer(
            payload.get("addressVersion"), "addressVersion", minimum=1
        )
        gross_atomic = _integer(payload.get("grossAtomic"), "grossAtomic", minimum=1)
        requested = payload.get("entries")
        if not isinstance(requested, list) or not requested:
            raise ValueError("entries_required")
        requested_entries = []
        for item in requested:
            if not isinstance(item, dict):
                raise ValueError("invalid_entry")
            requested_entries.append((
                _required_text(item.get("entryId"), "entryId"),
                _integer(item.get("addressVersion"), "addressVersion", minimum=1),
                _integer(item.get("amountAtomic"), "amountAtomic"),
            ))
        if len({item[0] for item in requested_entries}) != len(requested_entries):
            raise ValueError("duplicate_entry")
        if sum(item[2] for item in requested_entries) != gross_atomic:
            raise ValueError("gross_amount_mismatch")

        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = self._payment_snapshot(connection, intent_id)
                if existing is not None:
                    immutable = (
                        existing["producerUid"] == producer_uid
                        and existing["beneficiaryUid"] == beneficiary_uid
                        and existing["address"] == address
                        and existing["addressVersion"] == address_version
                        and int(existing["grossAtomic"]) == gross_atomic
                    )
                    previous_entries = sorted(
                        (item["entryId"], item["addressVersion"], int(item["amountAtomic"]))
                        for item in existing["entries"]
                    )
                    if not immutable or previous_entries != sorted(requested_entries):
                        raise ValueError("intent_conflict")
                    connection.commit()
                    return existing

                selected = []
                for entry_id, entry_version, entry_amount in requested_entries:
                    row = connection.execute(
                        "SELECT * FROM commission_entries WHERE entry_id = ?",
                        (entry_id,),
                    ).fetchone()
                    if row is None:
                        raise ValueError("entry_not_found")
                    if (
                        row["entry_kind"] != "commission"
                        or row["producer_uid"] != producer_uid
                        or row["beneficiary_uid"] != beneficiary_uid
                        or row["chain"] != "PRL"
                        or row["asset"] != "PRL"
                        or row["wallet"] != address
                        or row["address_version"] != address_version
                        or row["address_version"] != entry_version
                        or int(row["amount_atomic"]) != entry_amount
                        or row["beneficiary_role"] not in ("user", "genesis", "alpha")
                        or row["payment_status"] != "accrued_not_paid"
                        or row["payment_intent_id"] is not None
                        or row["payment_txid"] is not None
                    ):
                        raise ValueError("entry_unavailable")
                    if not self._event_snapshot_complete(connection, row["event_id"]):
                        raise ValueError("event_snapshot_incomplete")
                    selected.append(row)

                connection.execute(
                    """INSERT INTO payment_intents (
                        intent_id, producer_uid, beneficiary_uid, address,
                        address_version, gross_atomic, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'intent_reserved', ?, ?)""",
                    (
                        intent_id, producer_uid, beneficiary_uid, address,
                        address_version, str(gross_atomic), observed_at, observed_at,
                    ),
                )
                for row, (_, entry_version, entry_amount) in zip(
                    selected, requested_entries
                ):
                    connection.execute(
                        """INSERT INTO payment_intent_entries (
                            intent_id, entry_id, address_version, amount_atomic
                        ) VALUES (?, ?, ?, ?)""",
                        (intent_id, row["entry_id"], entry_version, str(entry_amount)),
                    )
                    cursor = connection.execute(
                        """UPDATE commission_entries
                           SET payment_status = 'intent_reserved', payment_intent_id = ?,
                               updated_at = ?
                           WHERE entry_id = ? AND payment_status = 'accrued_not_paid'
                             AND payment_intent_id IS NULL""",
                        (intent_id, observed_at, row["entry_id"]),
                    )
                    if cursor.rowcount != 1:
                        raise ValueError("entry_unavailable")
                connection.commit()
                return self._payment_snapshot(connection, intent_id)
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def sign_payment(self, producer_uid, payload, observed_at):
        producer_uid = _required_text(producer_uid, "producerUid")
        observed_at = _integer(observed_at, "observedAt")
        intent_id = _required_text(payload.get("intentId"), "intentId")
        txid = _required_text(payload.get("txid"), "txid")
        fee_atomic = _integer(payload.get("feeAtomic"), "feeAtomic")
        recipient_atomic = _integer(
            payload.get("recipientAmountAtomic"), "recipientAmountAtomic", minimum=1
        )
        expected = payload.get("expectedRecipient")
        if not isinstance(expected, dict):
            raise ValueError("expected_recipient_required")
        expected_address = _required_text(expected.get("address"), "expectedRecipient.address")
        expected_amount = _integer(
            expected.get("amountAtomic"), "expectedRecipient.amountAtomic", minimum=1
        )
        requested = payload.get("entries")
        if not isinstance(requested, list) or not requested:
            raise ValueError("entries_required")
        requested_entries = []
        for item in requested:
            if not isinstance(item, dict):
                raise ValueError("invalid_entry")
            requested_entries.append((
                _required_text(item.get("entryId"), "entryId"),
                _integer(item.get("addressVersion"), "addressVersion", minimum=1),
            ))
        if len({item[0] for item in requested_entries}) != len(requested_entries):
            raise ValueError("duplicate_entry")

        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = self._payment_snapshot(connection, intent_id)
                if existing is None or existing["producerUid"] != producer_uid:
                    raise ValueError("intent_not_found")
                immutable = (
                    existing["beneficiaryUid"] == payload.get("beneficiaryUid")
                    and existing["address"] == payload.get("address")
                    and existing["addressVersion"] == _integer(
                        payload.get("addressVersion"), "addressVersion", minimum=1
                    )
                    and int(existing["grossAtomic"]) == _integer(
                        payload.get("grossAtomic"), "grossAtomic", minimum=1
                    )
                )
                previous_entries = sorted(
                    (item["entryId"], item["addressVersion"])
                    for item in existing["entries"]
                )
                gross_atomic = int(existing["grossAtomic"])
                if not immutable or previous_entries != sorted(requested_entries):
                    raise ValueError("signed_immutable_mismatch")
                if (
                    fee_atomic >= gross_atomic
                    or recipient_atomic != gross_atomic - fee_atomic
                    or expected_address != existing["address"]
                    or expected_amount != recipient_atomic
                ):
                    raise ValueError("recipient_amount_mismatch")
                conflict = connection.execute(
                    """SELECT intent_id FROM payment_intents
                       WHERE payment_txid = ? AND intent_id != ?""",
                    (txid, intent_id),
                ).fetchone()
                if conflict is not None:
                    raise ValueError("txid_conflict")
                if existing["txid"] is not None:
                    if (
                        existing["txid"] != txid
                        or int(existing["feeAtomic"]) != fee_atomic
                        or int(existing["recipientAmountAtomic"]) != recipient_atomic
                    ):
                        raise ValueError("txid_conflict")
                    connection.commit()
                    return existing
                if existing["status"] != "intent_reserved":
                    raise ValueError("intent_not_signable")
                connection.execute(
                    """UPDATE payment_intents
                       SET payment_txid = ?, fee_atomic = ?, recipient_amount_atomic = ?,
                           status = 'signed', updated_at = ?
                       WHERE intent_id = ? AND status = 'intent_reserved'""",
                    (
                        txid, str(fee_atomic), str(recipient_atomic), observed_at,
                        intent_id,
                    ),
                )
                connection.execute(
                    """UPDATE commission_entries
                       SET payment_status = 'signed', payment_txid = ?, fee_atomic = ?,
                           recipient_amount_atomic = ?, updated_at = ?
                       WHERE payment_intent_id = ?""",
                    (txid, str(fee_atomic), str(recipient_atomic), observed_at, intent_id),
                )
                connection.commit()
                return self._payment_snapshot(connection, intent_id)
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def observe_payment(self, producer_uid, payload, observed_at):
        producer_uid = _required_text(producer_uid, "producerUid")
        observed_at = _integer(observed_at, "observedAt")
        intent_id = _required_text(payload.get("intentId"), "intentId")
        txid = _required_text(payload.get("txid"), "txid")
        node_status = _required_text(payload.get("status"), "status")
        confirmations = _integer(payload.get("confirmations"), "confirmations")
        reason = payload.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("reason must be a string")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = self._payment_snapshot(connection, intent_id)
                if (
                    existing is None
                    or existing["producerUid"] != producer_uid
                    or existing["txid"] != txid
                ):
                    raise ValueError("payment_observation_mismatch")
                connection.execute(
                    """INSERT INTO payment_observations (
                        intent_id, payment_txid, node_status, confirmations,
                        reason, observed_at
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (intent_id, txid, node_status, confirmations, reason, observed_at),
                )
                status = existing["status"]
                review_reason = existing["reviewReason"]
                if status not in ("paid", "manual_review"):
                    if node_status.lower() in ("reorg", "reorged", "reverted"):
                        status = "manual_review"
                        review_reason = "node_reported_reorg"
                    elif node_status.lower() == "broadcast":
                        status = "broadcast"
                    else:
                        status = "confirming"
                    connection.execute(
                        """UPDATE payment_intents
                           SET status = ?, node_status = ?, node_confirmations = ?,
                               review_reason = ?, updated_at = ?
                           WHERE intent_id = ?""",
                        (
                            status, node_status, confirmations, review_reason,
                            observed_at, intent_id,
                        ),
                    )
                    connection.execute(
                        """UPDATE commission_entries
                           SET payment_status = ?, updated_at = ?
                           WHERE payment_intent_id = ?""",
                        (status, observed_at, intent_id),
                    )
                connection.commit()
                return {"accepted": True, "intentId": intent_id, "status": status}
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def list_payment_observations(self, intent_id):
        intent_id = _required_text(intent_id, "intentId")
        with self._lock:
            connection = self._connect()
            try:
                rows = connection.execute(
                    """SELECT * FROM payment_observations
                       WHERE intent_id = ? ORDER BY observation_id""",
                    (intent_id,),
                ).fetchall()
            finally:
                connection.close()
        return [{
            "observationId": row["observation_id"],
            "intentId": row["intent_id"],
            "txid": row["payment_txid"],
            "status": row["node_status"],
            "confirmations": row["confirmations"],
            "reason": row["reason"],
            "observedAt": row["observed_at"],
        } for row in rows]

    def list_pending_payments(self):
        with self._lock:
            connection = self._connect()
            try:
                rows = connection.execute(
                    """SELECT intent_id FROM payment_intents
                       WHERE payment_txid IS NOT NULL
                         AND status IN ('signed', 'broadcast', 'confirming')
                       ORDER BY created_at, intent_id"""
                ).fetchall()
                return [self._payment_snapshot(connection, row["intent_id"]) for row in rows]
            finally:
                connection.close()

    def record_independent_confirmations(self, intent_id, confirmations, observed_at):
        intent_id = _required_text(intent_id, "intentId")
        confirmations = _integer(confirmations, "confirmations")
        observed_at = _integer(observed_at, "observedAt")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = self._payment_snapshot(connection, intent_id)
                if existing is None:
                    raise ValueError("intent_not_found")
                previous = existing["independentConfirmations"]
                if previous is not None and confirmations < previous:
                    connection.execute(
                        """UPDATE payment_intents
                           SET independent_confirmations = ?, status = 'manual_review',
                               review_reason = 'confirmation_regression', updated_at = ?
                           WHERE intent_id = ?""",
                        (confirmations, observed_at, intent_id),
                    )
                    connection.execute(
                        """UPDATE commission_entries
                           SET payment_status = 'manual_review', updated_at = ?
                           WHERE payment_intent_id = ?""",
                        (observed_at, intent_id),
                    )
                    status = "manual_review"
                else:
                    status = existing["status"]
                    if status not in ("paid", "manual_review"):
                        status = "confirming"
                    connection.execute(
                        """UPDATE payment_intents
                           SET independent_confirmations = ?, status = ?, updated_at = ?
                           WHERE intent_id = ?""",
                        (confirmations, status, observed_at, intent_id),
                    )
                    if status == "confirming":
                        connection.execute(
                            """UPDATE commission_entries
                               SET payment_status = 'confirming', updated_at = ?
                               WHERE payment_intent_id = ?""",
                            (observed_at, intent_id),
                        )
                connection.commit()
                return status
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def mark_payment_manual_review(self, intent_id, reason, observed_at):
        intent_id = _required_text(intent_id, "intentId")
        reason = _required_text(reason, "reason")
        observed_at = _integer(observed_at, "observedAt")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    """UPDATE payment_intents
                       SET status = 'manual_review', review_reason = ?, updated_at = ?
                       WHERE intent_id = ? AND status != 'paid'""",
                    (reason, observed_at, intent_id),
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return False
                connection.execute(
                    """UPDATE commission_entries
                       SET payment_status = 'manual_review', updated_at = ?
                       WHERE payment_intent_id = ?""",
                    (observed_at, intent_id),
                )
                connection.commit()
                return True
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def mark_payment_paid(self, intent_id, txid, confirmations, observed_at):
        intent_id = _required_text(intent_id, "intentId")
        txid = _required_text(txid, "txid")
        confirmations = _integer(confirmations, "confirmations")
        observed_at = _integer(observed_at, "observedAt")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    """UPDATE payment_intents
                       SET status = 'paid', independent_confirmations = ?,
                           confirmed_at = ?, updated_at = ?, review_reason = NULL
                       WHERE intent_id = ? AND payment_txid = ?
                         AND status IN ('signed', 'broadcast', 'confirming')""",
                    (confirmations, observed_at, observed_at, intent_id, txid),
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    return False
                connection.execute(
                    """UPDATE commission_entries
                       SET payment_status = 'paid', confirmed_at = ?, updated_at = ?
                       WHERE payment_intent_id = ? AND payment_txid = ?""",
                    (observed_at, observed_at, intent_id, txid),
                )
                connection.commit()
                return True
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
