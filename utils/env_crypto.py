"""Fernet-encrypt the .env.* files so they can be committed, keyed by ENV_SECRET_KEY.

utils/config.py decrypts .env.shared.enc and .env.<ENV>.enc in memory when there is no plaintext file; `decrypt`
writes the plaintext file back out for editing (re-`encrypt` it afterwards)."""

import argparse
import os
import sys
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

KEY_ENV_VAR = "ENV_SECRET_KEY"


def _fernet(key: str) -> Fernet:
    return Fernet(key.encode())


def _require_key() -> str:
    key = os.environ.get(KEY_ENV_VAR)
    if not key:
        raise SystemExit(
            f"{KEY_ENV_VAR} is not set. Generate one with "
            "'uv run python -m utils.env_crypto generate-key' and export it."
        )
    return key


def encrypt_file(src: Path, key: str) -> Path:
    dest = src.parent / f"{src.name}.enc"
    dest.write_bytes(_fernet(key).encrypt(src.read_bytes()))
    return dest


def decrypt_bytes(enc_src: Path, key: str) -> bytes:
    try:
        return _fernet(key).decrypt(enc_src.read_bytes())
    except InvalidToken:
        raise SystemExit(f"Could not decrypt {enc_src} — wrong {KEY_ENV_VAR} or corrupted file.") from None


def decrypt_file(enc_src: Path, key: str) -> Path:
    if enc_src.suffix != ".enc":
        raise SystemExit(f"expected a .enc file, got {enc_src}")
    dest = enc_src.parent / enc_src.stem
    dest.write_bytes(decrypt_bytes(enc_src, key))
    dest.chmod(0o600)  # plaintext secrets: owner-only
    return dest


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("generate-key", help=f"Print a new key to store as {KEY_ENV_VAR}")

    encrypt_parser = sub.add_parser("encrypt", help="Encrypt a plaintext .env.* file")
    encrypt_parser.add_argument("path", type=Path, help="e.g. .env.stage")

    decrypt_parser = sub.add_parser("decrypt", help="Decrypt a .env.*.enc file to plaintext")
    decrypt_parser.add_argument("path", type=Path, help="e.g. .env.stage.enc")

    args = parser.parse_args(argv)

    if args.command == "generate-key":
        print(Fernet.generate_key().decode())
        return

    if args.command == "encrypt":
        dest = encrypt_file(args.path, _require_key())
        print(f"wrote {dest}")
        return

    if args.command == "decrypt":
        dest = decrypt_file(args.path, _require_key())
        print(f"wrote {dest}")
        return


if __name__ == "__main__":
    main(sys.argv[1:])
