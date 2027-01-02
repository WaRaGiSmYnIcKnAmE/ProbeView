"""Offline release signing. Keep the private key outside the source tree."""

import argparse
from pathlib import Path
import hashlib
import re
import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("key", type=Path)
    parser.add_argument("--init", action="store_true")
    parser.add_argument("archives", type=Path, nargs="*")
    args = parser.parse_args()
    if args.key.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Keep the key outside the repository")
    if args.init:
        key = Ed25519PrivateKey.generate()
        with os.fdopen(
            os.open(args.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as fd:
            fd.write(key.private_bytes_raw())
    else:
        key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    print(key.public_key().public_bytes_raw().hex())
    for path in args.archives:
        if not re.fullmatch(
            r"ProbeView-[0-9]+\.[0-9]+\.[0-9]+-(Windows-x64-Portable|macOS-arm64)\.zip",
            path.name,
        ):
            parser.error("Expected a versioned ProbeView ZIP")
        with path.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").digest()
        path.with_suffix(".zip.sig").write_bytes(
            key.sign(path.name.encode() + b"\n" + digest)
        )


if __name__ == "__main__":
    main()
