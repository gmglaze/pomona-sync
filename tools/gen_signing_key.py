"""Make the Pomona release signing key: once, by the maintainer, on their own computer.

  python tools/gen_signing_key.py PATH

Writes a new Ed25519 secret key to PATH in minisign's own format, not password-protected (the same as
`minisign -G -W`; two lines of text), and prints the public key line to put in pomona/updater.py as PUBLIC_KEY.
It never overwrites an existing file. Keep PATH private and off any synced or shared folder: anyone holding it can
sign updates that every installed copy will run. It is also what goes in the MINISIGN_SECRET_KEY secret of the
release-signing environment on GitHub:

  gh secret set MINISIGN_SECRET_KEY --env release-signing < PATH

Losing the key means installed copies can't take signed updates from a new key: they would need a manual install
of a build with the new public key. Keep a backup somewhere offline.
"""

import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import sign_release  # noqa: E402


def new_key():
    """(secret key file text, public key line) for a brand-new key with a random 8-byte key id, as minisign does."""
    seed = Ed25519PrivateKey.generate().private_bytes_raw()
    text = sign_release.secret_key_text(seed, secrets.token_bytes(8))
    return text, sign_release.public_key_of(text)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    path = Path(argv[0])
    text, public = new_key()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        print(
            f"{path} already exists; not overwritten (a new key would lock out every installed copy)", file=sys.stderr
        )
        return 1
    with os.fdopen(fd, "wb") as f:
        f.write(text.encode("ascii"))
    key_id = sign_release.key_id_hex(sign_release.load_secret_key(text)[0])
    print(f"Secret key {key_id} written to {path}. Keep it private and backed up offline.")
    print("Put this line in pomona/updater.py:")
    print(f'PUBLIC_KEY = "{public}"')
    print(f"Check a signed file with the standard tool:  minisign -Vm Pomona-Setup.exe -P {public}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
