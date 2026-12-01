#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json


PRL_BINDING_PURPOSE = "StoneVast PRL payout"


class PrlAddressError(Exception):
    def __init__(self, code, message=None):
        super(PrlAddressError, self).__init__(message or code)
        self.code = code


class UnavailablePrlAddressVerifier(object):
    available = False
    reason = "PRL_OFFICIAL_SPECIFICATION_UNVERIFIED"

    def validate_address(self, address):
        raise PrlAddressError("prl_address_verification_unavailable")

    def verify_binding(self, address, message, signature):
        raise PrlAddressError("prl_signature_verification_unavailable")


class FakePrlAddressVerifier(object):
    """仅用于自动化测试；不代表任何真实 PRL 地址或签名规范。"""

    available = True

    def validate_address(self, address):
        return isinstance(address, str) and address.startswith("prl1") and len(address) > 4

    def verify_binding(self, address, message, signature):
        return self.validate_address(address) and signature == "fake-valid-signature"


def canonical_binding_message(uid, address, nonce, expires_at, previous_address_version):
    """内部授权信封；真实签名编码仍须由已核验的 PRL 官方适配器处理。"""
    return json.dumps({
        "address": address,
        "expiresAt": expires_at,
        "nonce": nonce,
        "previousAddressVersion": previous_address_version,
        "purpose": PRL_BINDING_PURPOSE,
        "uid": uid,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
