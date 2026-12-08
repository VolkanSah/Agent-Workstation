"""Authenticated encryption with caller-supplied, non-empty context (AAD).

File operations are atomic: no destination is replaced before authentication.
This API intentionally does not decrypt legacy three-field ciphertexts.
"""
from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path
import tempfile

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes
from cryptography.exceptions import InvalidTag


class Encryption:
    @staticmethod
    def generate_salt() -> str:
        return os.urandom(16).hex()

    def __init__(self, master_key: str, salt: str):
        if not isinstance(master_key, str) or len(master_key) < 32:
            raise ValueError("master key must have at least 32 characters")
        try:
            raw_salt = bytes.fromhex(salt)
        except (ValueError, TypeError):
            raise ValueError("invalid salt") from None
        if len(raw_salt) != 16:
            raise ValueError("invalid salt length")
        key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32,
                         salt=raw_salt, iterations=600_000).derive(master_key.encode())
        self._aead = AESGCM(key)

    @staticmethod
    def _aad(context: str) -> bytes:
        if not isinstance(context, str) or not context.strip():
            raise ValueError("encryption context required")
        return context.encode("utf-8")

    def encrypt(self, text: str, *, context: str) -> str:
        nonce = os.urandom(12)
        blob = nonce + self._aead.encrypt(nonce, text.encode("utf-8"), self._aad(context))
        return base64.b64encode(blob).decode("ascii")

    def decrypt(self, encoded: str, *, context: str) -> str:
        try:
            blob = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("invalid ciphertext") from None
        if len(blob) < 29:
            raise ValueError("invalid ciphertext")
        try:
            return self._aead.decrypt(blob[:12], blob[12:], self._aad(context)).decode("utf-8")
        except InvalidTag:
            raise ValueError("authentication failed") from None

    def _atomic_write(self, destination: Path, payload: bytes) -> None:
        target = Path(destination)
        # Files are not linked or reopened through a predictable temporary name.
        fd, name = tempfile.mkstemp(prefix=".encrypted-", dir=target.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            os.replace(name, target)
            # Persist rename on supported Unix filesystems.
            directory_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except BaseException:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass
            raise

    def encrypt_file(self, source: Path, destination: Path, *, context: str) -> None:
        # Bound memory; streaming GCM can be added after a reviewed file format.
        size = Path(source).stat().st_size
        if size > 16 * 1024 * 1024:
            raise ValueError("file too large for bounded encryption")
        nonce = os.urandom(12)
        blob = nonce + self._aead.encrypt(nonce, Path(source).read_bytes(), self._aad(context))
        self._atomic_write(Path(destination), blob)

    def decrypt_file(self, source: Path, destination: Path, *, context: str) -> None:
        size = Path(source).stat().st_size
        if size < 29 or size > 16 * 1024 * 1024 + 28:
            raise ValueError("invalid encrypted file size")
        blob = Path(source).read_bytes()
        try:
            plain = self._aead.decrypt(blob[:12], blob[12:], self._aad(context))
        except InvalidTag:
            raise ValueError("authentication failed") from None
        self._atomic_write(Path(destination), plain)
