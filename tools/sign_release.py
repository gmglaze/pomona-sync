"""Sign a release file with the Pomona release key, writing <file>.minisig in minisign's format.

  python tools/sign_release.py dist/Pomona-Setup.exe --tag v1.2.0 [--key FILE] [--check-app-key]

The secret key is read from --key FILE, or else from the environment variable MINISIGN_SECRET_KEY (the key file's
whole text, or just its second line). Make one with tools/gen_signing_key.py; a key made with `minisign -G -W`
works too. Password-protected minisign keys are refused: use an unencrypted key and keep it private instead.

The signature is minisign's prehashed form ("ED": Ed25519 over the BLAKE2b-512 of the file), so the standard tool
checks it:  minisign -Vm Pomona-Setup.exe -P <public key>

Its trusted comment (signed too) names the file and the release tag, for example
  timestamp:1795900000<TAB>file:Pomona-Setup.exe<TAB>tag:v1.2.0<TAB>hashed
The app installs an update only when the signature checks out with the key built into it AND names that file and
that release's tag, so a genuine signature can't be re-used to pass an old installer off as a newer release.
To sign with the minisign tool instead: minisign -S -s KEY -m Pomona-Setup.exe -t "file:Pomona-Setup.exe tag:v1.2.0"

--check-app-key also checks the new signature the way the app will, with the public key in pomona/updater.py, and
fails without writing the .minisig when that key is still the placeholder or isn't this key's: the release workflow
uses it, so a release that no installed copy would accept is never published.

Exit code 0 when <file>.minisig was written, 1 when nothing was signed.
"""

import argparse
import base64
import binascii
import hashlib
import os
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ENV = "MINISIGN_SECRET_KEY"
# minisign's secret key layout: algorithm "Ed", key derivation ("Sc" = scrypt, or two zero bytes = not encrypted),
# checksum algorithm "B2", 32 bytes salt, 8 + 8 bytes scrypt limits, then key id (8), secret key (64: the 32-byte
# seed and the 32-byte public key) and a BLAKE2b-256 checksum (32) of algorithm, key id and secret key.
SECRET_KEY_BYTES = 2 + 2 + 2 + 32 + 8 + 8 + 8 + 64 + 32
KDF_NONE, KDF_SCRYPT = b"\0\0", b"Sc"
CHUNK = 1 << 20


def key_id_hex(key_id: bytes) -> str:
    """The key id as minisign prints it (a little-endian 64-bit number in hex)."""
    return key_id[::-1].hex().upper()


def _checksum(key_id: bytes, sk: bytes) -> bytes:
    return hashlib.blake2b(b"Ed" + key_id + sk, digest_size=32).digest()


def public_key_line(key_id: bytes, public: bytes) -> str:
    """The base64 public key line minisign uses ("RW..."): algorithm "Ed", key id, Ed25519 public key."""
    return base64.b64encode(b"Ed" + key_id + public).decode()


def secret_key_text(seed: bytes, key_id: bytes) -> str:
    """A secret key file in minisign's own unencrypted format (what `minisign -G -W` writes)."""
    public = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
    sk = seed + public
    raw = b"Ed" + KDF_NONE + b"B2" + bytes(32 + 8 + 8) + key_id + sk + _checksum(key_id, sk)
    return (
        f"untrusted comment: Pomona release signing key {key_id_hex(key_id)} (minisign format, no password). "
        "Keep it private.\n" + base64.b64encode(raw).decode() + "\n"
    )


def load_secret_key(text: str):
    """(key id, Ed25519PrivateKey) from a minisign secret key file's text or its base64 line;
    ValueError if it isn't one."""
    lines = [
        ln.strip() for ln in (text or "").strip().splitlines() if ln.strip() and not ln.startswith("untrusted comment:")
    ]
    if len(lines) != 1:
        raise ValueError("that isn't a minisign secret key (expected one base64 line)")
    try:
        raw = base64.b64decode(lines[0], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("that isn't a minisign secret key (not base64)") from None
    if len(raw) != SECRET_KEY_BYTES or raw[:2] != b"Ed" or raw[4:6] != b"B2":
        raise ValueError("that isn't a minisign Ed25519 secret key")
    if raw[2:4] == KDF_SCRYPT:
        raise ValueError(
            "this secret key is password-protected; use an unencrypted key (tools/gen_signing_key.py or minisign -G -W)"
        )
    if raw[2:4] != KDF_NONE:
        raise ValueError("unknown key protection in this secret key")
    key_id, sk, chk = raw[54:62], raw[62:126], raw[126:158]
    if chk != bytes(32) and chk != _checksum(
        key_id, sk
    ):  # minisign 0.11 leaves the checksum of an unencrypted key empty
        raise ValueError("this secret key's checksum doesn't match: the key is damaged")
    private = Ed25519PrivateKey.from_private_bytes(sk[:32])
    if private.public_key().public_bytes_raw() != sk[32:]:
        raise ValueError("this secret key's two halves don't match: the key is damaged")
    return key_id, private


def public_key_of(secret_text: str) -> str:
    key_id, private = load_secret_key(secret_text)
    return public_key_line(key_id, private.public_key().public_bytes_raw())


def trusted_comment(file_name: str, tag=None, when=None) -> str:
    """minisign's default trusted comment, plus the release tag."""
    parts = [f"timestamp:{int(time.time() if when is None else when)}", f"file:{file_name}"]
    if tag:
        parts.append(f"tag:{tag}")
    return "\t".join([*parts, "hashed"])


def _sign_digest(digest: bytes, secret_text: str, trusted: str, untrusted=None) -> str:
    if "\n" in trusted or "\r" in trusted:
        raise ValueError("the trusted comment must be one line")
    key_id, private = load_secret_key(secret_text)
    sig = private.sign(digest)
    global_sig = private.sign(sig + trusted.encode("utf-8"))
    untrusted = untrusted or f"signature from Pomona release key {key_id_hex(key_id)}"
    return (
        f"untrusted comment: {untrusted}\n{base64.b64encode(b'ED' + key_id + sig).decode()}\n"
        f"trusted comment: {trusted}\n{base64.b64encode(global_sig).decode()}\n"
    )


def sign_bytes(data: bytes, secret_text: str, trusted: str, untrusted=None) -> str:
    """The .minisig text for data (prehashed: Ed25519 over BLAKE2b-512, minisign's default since 0.10)."""
    return _sign_digest(hashlib.blake2b(data, digest_size=64).digest(), secret_text, trusted, untrusted)


def sign_file(path, secret_text: str, trusted: str, untrusted=None) -> str:
    h = hashlib.blake2b(digest_size=64)
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return _sign_digest(h.digest(), secret_text, trusted, untrusted)


def _check_with_app_key(path: Path, text: str, tag: str, secret: str):
    """Check the signature as an installed copy will (the keys in pomona/updater.py, this file name and tag), and that
    the key fits the tag: the staging key for a release candidate, the release key for a release. So a release key
    pasted into the staging environment, where runs need no approval, is refused instead of used."""
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from pomona import updater

    if path.name != updater.ASSET:
        raise ValueError(f"the app only installs {updater.ASSET}, not {path.name}")
    candidate = updater.is_candidate(tag)
    want = updater.STAGING_KEY if candidate else updater.PUBLIC_KEY
    if want == updater.NO_KEY:
        raise ValueError(f"the app has no {'staging' if candidate else 'release'} key, so {tag} can't be signed for it")
    got = load_secret_key(secret)[0]
    if got != updater.public_key(want)[0]:
        need = (
            "the staging key (environment staging-signing)"
            if candidate
            else "the release key (environment release-signing)"
        )
        raise ValueError(
            f"{tag} must be signed with {need}, but this is key {key_id_hex(got)}; "
            "check which key each environment holds"
        )
    updater.verify_file(path, text, tag, channel="staging" if candidate else "production")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sign a release file with the Pomona release key (writes FILE.minisig).")
    ap.add_argument("file")
    ap.add_argument("--key", help=f"secret key file (default: the {ENV} environment variable)")
    ap.add_argument("--tag", help="the release tag, e.g. v1.2.0 (put in the signed comment; the app requires it)")
    ap.add_argument("--trusted-comment", help="a trusted comment of your own instead of timestamp, file, tag")
    ap.add_argument("--check-app-key", action="store_true", help="also verify with the public key in pomona/updater.py")
    a = ap.parse_args(argv)
    path = Path(a.file)
    out = path.with_name(path.name + ".minisig")
    try:
        if a.key:
            secret = Path(a.key).read_text(encoding="utf-8")
        elif os.environ.get(ENV):
            secret = os.environ[ENV]
        else:
            raise ValueError(f"no secret key: pass --key FILE or set {ENV}")
        if a.check_app_key and not a.tag:
            raise ValueError("--check-app-key needs --tag")
        text = sign_file(path, secret, a.trusted_comment or trusted_comment(path.name, a.tag))
        if a.check_app_key:
            _check_with_app_key(path, text, a.tag, secret)
        with open(out, "wb") as f:
            f.write(text.encode("utf-8"))
    except (OSError, ValueError) as e:
        print(f"not signed: {e}", file=sys.stderr)
        return 1
    if not a.tag:
        print("note: no --tag, so the app won't accept this signature for an update", file=sys.stderr)
    print(f"wrote {out} (key {key_id_hex(load_secret_key(secret)[0])})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
