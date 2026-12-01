#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os

from commission import ancestor_chain


DEFAULT_DATA_DIR = "/www/wwwroot/stonevast_data"


def _prl_address(user):
    payout = user.get("prl_payout")
    if not isinstance(payout, dict):
        return "", None
    address = payout.get("address")
    version = payout.get("addressVersion")
    if isinstance(version, bool):
        return "", None
    if isinstance(version, str) and version.isdigit():
        version = int(version)
    if not isinstance(version, int) or version <= 0:
        return "", None
    if not isinstance(address, str) or not address.strip():
        return "", None
    return address.strip(), version


class CommissionResolver(object):
    def __init__(self, data_dir=None):
        self.data_dir = data_dir or os.environ.get("SV_DATA_DIR", DEFAULT_DATA_DIR)
        self.users_path = os.path.join(self.data_dir, "users.json")

    def _load_users(self):
        with open(self.users_path, "r", encoding="utf-8") as handle:
            users = json.load(handle)
        if not isinstance(users, dict):
            raise ValueError("users.json must contain an object")
        return users

    def __call__(self, event):
        if not isinstance(event, dict):
            raise ValueError("event must be an object")
        producer_uid = event.get("producerUid")
        if producer_uid is None:
            return None
        if not isinstance(producer_uid, str):
            raise ValueError("producerUid must be a string")
        if not producer_uid.strip():
            return None
        producer_uid = producer_uid.strip()
        users = self._load_users()
        ancestors = ancestor_chain(users, producer_uid, strict=True)
        if str(event.get("chain", "")).upper() == "PRL":
            for ancestor in ancestors:
                wallet, address_version = _prl_address(users[ancestor["uid"]])
                ancestor["wallet"] = wallet
                ancestor["addressVersion"] = address_version
        return {"producerUid": producer_uid, "ancestors": ancestors}
