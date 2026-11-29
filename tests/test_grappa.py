"""Signing of the sync operation file (grappa.py): known-answer vectors from rustunes, plus the refusals.

The four vectors are rustunes' own, copied into VECTORS below from rustunes' tests/fixtures/grappa-fixed-vectors.plist
(1,199 bytes, SHA-256 737a226e...6e4e, rustunes commit 70f7da8, MIT licence, see docs/third-party-notices.html); this repo
has no copy of that file. They are synthetic: no phone or library data. Each
gives the 83-byte reply, its decoded plaintext, the derived HMAC key, an operation and the 21-byte sidecar the
iPod expects for it, so every stage of the calculation is pinned, not only the end result."""

import hashlib
import hmac

import pytest

from pomona.core import grappa

VECTORS = [
    {
        "reply": "010101b2d925e367650bd13c1f7a9dc3b19c402d54656bdba01a4e9280b2d19642a34a0664c516d7f638f037b40a0d5b2e18b68a"
        "556e619be9e1b384234a02df4076bffa4c46300ff8478a1160ec4169e3cc48",
        "operation": "13",
        "decoded": "1ffdff0cb6ecda47679cc4dbfe14c827975c5809904a9e4e1a4cc8033f9d3e84d67d537a9079b81b04e5eb01453b606bea9587e3"
        "dd3b14c087957e44d3054756",
        "key": "a5f24c71567582eb89414f0aa3fe1000",
        "sidecar": "01907d3304fd17e06380cd1d8e06fbc0d6876042c4",
    },
    {
        "reply": "0101d5ebbc740fc24a36de7645b5d2e0719340fb549801d9bed9cf8d74d81b4e62d11f1373bfb7114e415040b44812a0e01e07fc"
        "610b678755f7f2943b2550aab24a93c91642aef03f49016f08743eae71aa9b",
        "operation": "317d82",
        "decoded": "164ad6afc345b1b74e88d759c1a09d40ef5e53689106dbae168c6f7e81c41aa50c0a0815d468d2229a39b3358396212454bda57e"
        "df9eec48c603129025a7ec19",
        "key": "67098c5a2685b00fafde1b454e135dff",
        "sidecar": "01646b912e7b3e713c7ca47de8dc21360b7a7437e9",
    },
    {
        "reply": "0101807fe896552b2849a7f28660438ba50a40e8406604c4b8e955726e81d18555595ebe1a217972f557fc9ee822bd3cd88d5fa5"
        "daf4a89cc0a47cacd158a518b0b823fb9263d86571a13f7ce51d4a78b225fd",
        "operation": "20c37bae43d5298293e260cb7134e4eaffb59116f58a05acd281a8dba0e303275762be0e19e99f51d8798448cec21ba7577b65"
        "88a9d90c",
        "decoded": "5337d224eb199454a51050ae38aa6862ea76b96fc3a434427bdbac1f3782d893657dfd2a5f1c5de6f06e74b74560bdd2497cb890"
        "ce534294f1386ada860576ed",
        "key": "248ca8186d01c8a5bf1d463ee3f46ff5",
        "sidecar": "010a89d838660feb3448629a4a2717e7c015914bba",
    },
    {
        "reply": "0101df5a295c0f6d281b486d5c07a6eb7c9a405d97b31b076ee0e9f6d2b3d1acaaaa89cd65000c0341e62937657fc1c76d09aece"
        "ef47898088677b95fdfceea6673531cf9636eb5128779a5c0b2e9e9075c2fb",
        "operation": "d0980acdf15a514373fc9e974706531351d172f9e088a6aa9507b14db12cd8c7d2441914349db04c3d4e2d66c2d885a3d0964e"
        "f9e16eb732",
        "decoded": "e9bfc1bda60513910944d9dfe907fba19c03e973760d4e4f688c0927f4f962d94f052810a44f4ca88311b4b42fd55b2c5ff58822"
        "38fb6675b7f581ea475b9ac1",
        "key": "9ee34cda6c520b63195e5795b7ae797e",
        "sidecar": "014d99d203a10244e2cfe2b630f1859d5d49011b2a",
    },
]
# the fixed request every vector was made for (and the only one Pomona ever sends)
REQUEST = (
    "0101111111111111111111111111111111110440bc2785e0dbf166361e07980a5ea48dba95b3b8ea265d62aefea51bb7b190e0b771"
    "26290ad39bb13fecc08c25a9561c517ac11e64905da029e61bdfd0ba22c313"
)


def _v(i, k):
    return bytes.fromhex(VECTORS[i][k])


def test_host_request_is_the_one_the_vectors_were_made_for():
    assert bytes.fromhex(REQUEST) == grappa.HOST_REQUEST and len(grappa.HOST_REQUEST) == 84


@pytest.mark.parametrize("i", range(len(VECTORS)))
def test_known_answer_vectors_match_every_stage(i):
    assert grappa.decode_reply(_v(i, "reply")) == _v(i, "decoded")
    s = grappa.FixedHostSession(_v(i, "reply"))
    assert s.key == _v(i, "key")
    assert s.sign(_v(i, "operation")) == _v(i, "sidecar")


@pytest.mark.parametrize("i", range(len(VECTORS)))
def test_sidecar_is_a_masked_hmac_sha1_of_the_exact_bytes(i):
    """The sidecar is 0x01 then HMAC-SHA1(key, operation) XOR the tag mask from the decoded reply: recomputed here
    from the vector's decoded plaintext and key, independently of FixedHostSession."""
    d = _v(i, "decoded")
    mask = bytes(d[18 + j] ^ grappa.TAG_XOR[j] for j in range(20))
    tag = hmac.new(_v(i, "key"), _v(i, "operation"), hashlib.sha1).digest()
    assert _v(i, "sidecar") == b"\x01" + bytes(a ^ b for a, b in zip(tag, mask, strict=True))
    assert grappa.FixedHostSession(_v(i, "reply")).tag_mask == mask


@pytest.mark.parametrize("length", [0, 1, 2, 18, 19, 64, 82, 84, 4096])
def test_a_reply_of_the_wrong_length_is_refused(length):
    reply = _v(0, "reply").ljust(length, b"\0")[:length]
    with pytest.raises(ValueError, match="83 bytes"):
        grappa.decode_reply(reply)
    with pytest.raises(ValueError):
        grappa.FixedHostSession(reply)


@pytest.mark.parametrize("byte", [0, 1, 18])
def test_a_reply_with_another_envelope_is_refused(byte):
    reply = bytearray(_v(0, "reply"))
    reply[byte] ^= 1
    with pytest.raises(ValueError, match="envelope"):
        grappa.FixedHostSession(bytes(reply))


def test_a_changed_ciphertext_byte_changes_the_key():
    """The envelope checks don't authenticate the reply: a flipped ciphertext byte decodes to another key, and so
    to a signature the iPod would refuse. Pinned so a port change can't silently start accepting it differently."""
    reply = bytearray(_v(0, "reply"))
    reply[40] ^= 0x80
    s = grappa.FixedHostSession(bytes(reply))
    assert s.key != _v(0, "key") and s.sign(_v(0, "operation")) != _v(0, "sidecar")


def test_operation_length_is_bounded():
    s = grappa.FixedHostSession(_v(0, "reply"))
    with pytest.raises(ValueError):
        s.sign(b"")
    with pytest.raises(ValueError):
        s.sign(bytes(grappa.MAX_OPERATION_BYTES + 1))
    assert len(s.sign(bytes(grappa.MAX_OPERATION_BYTES))) == 21


def test_signature_covers_every_byte_and_is_deterministic():
    s = grappa.FixedHostSession(_v(0, "reply"))
    original = s.sign(b"<plist/>\n")
    assert original == grappa.FixedHostSession(_v(0, "reply")).sign(b"<plist/>\n")
    for variant in (b"<plist/>", b"<plist/>\r\n", b"<plist/>\n\0"):
        assert s.sign(variant) != original
    assert original[0] == 1 and len(original) == 21


def test_sessions_from_different_replies_sign_differently():
    op = _v(2, "operation")
    sigs = {grappa.FixedHostSession(_v(i, "reply")).sign(op) for i in range(len(VECTORS))}
    assert len(sigs) == len(VECTORS)
