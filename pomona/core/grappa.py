"""Signing of the Music operation file (Grappa sidecar, .cig).

Python port of rustunes music-protocol/src/protocol/signing.rs (MIT licence,
Copyright (c) the rustunes authors). The calculation itself was distilled by
rustunes from the public go-tunes project; see the rustunes docs, chapter 02
section 11.4. Uses only standard AES-128, CBC, HMAC and SHA-1."""

import hashlib
import hmac

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

HOST_REQUEST = bytes(
    [
        0x01,
        0x01,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x11,
        0x04,
        0x40,
        0xBC,
        0x27,
        0x85,
        0xE0,
        0xDB,
        0xF1,
        0x66,
        0x36,
        0x1E,
        0x07,
        0x98,
        0x0A,
        0x5E,
        0xA4,
        0x8D,
        0xBA,
        0x95,
        0xB3,
        0xB8,
        0xEA,
        0x26,
        0x5D,
        0x62,
        0xAE,
        0xFE,
        0xA5,
        0x1B,
        0xB7,
        0xB1,
        0x90,
        0xE0,
        0xB7,
        0x71,
        0x26,
        0x29,
        0x0A,
        0xD3,
        0x9B,
        0xB1,
        0x3F,
        0xEC,
        0xC0,
        0x8C,
        0x25,
        0xA9,
        0x56,
        0x1C,
        0x51,
        0x7A,
        0xC1,
        0x1E,
        0x64,
        0x90,
        0x5D,
        0xA0,
        0x29,
        0xE6,
        0x1B,
        0xDF,
        0xD0,
        0xBA,
        0x22,
        0xC3,
        0x13,
    ]
)
WRAP_KEY = bytes.fromhex("7776eb98ab6ce602e8e892e41ba7e915")
KEY_XOR = bytes.fromhex("c6c7c4c5cacbc8c9cecfcccdb2b3b0b1")
TAG_XOR = bytes.fromhex("f9fafbfcfdfefff0f1f2f3f4f5f6f7e8e9eaebec")
MAX_OPERATION_BYTES = 4 * 1024 * 1024


def decode_reply(reply: bytes) -> bytes:
    if len(reply) != 83:
        raise ValueError("Grappa reply must contain exactly 83 bytes")
    if reply[:2] != b"\x01\x01" or reply[18] != 0x40:
        raise ValueError("unsupported Grappa reply envelope")
    dec = Cipher(algorithms.AES(b"\x95" * 16), modes.CBC(reply[2:18])).decryptor()
    return dec.update(reply[19:83]) + dec.finalize()


class FixedHostSession:
    def __init__(self, reply: bytes):
        d = decode_reply(reply)
        k = bytes(d[1 + i] ^ d[39 + i] ^ KEY_XOR[i] for i in range(16))
        enc = Cipher(algorithms.AES(WRAP_KEY), modes.ECB()).encryptor()
        self.key = enc.update(k) + enc.finalize()
        self.tag_mask = bytes(d[18 + i] ^ TAG_XOR[i] for i in range(20))

    def sign(self, operation: bytes) -> bytes:
        if not (0 < len(operation) <= MAX_OPERATION_BYTES):
            raise ValueError("operation length out of range")
        tag = hmac.new(self.key, operation, hashlib.sha1).digest()
        return b"\x01" + bytes(t ^ m for t, m in zip(tag, self.tag_mask, strict=True))
