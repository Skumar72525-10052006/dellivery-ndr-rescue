"""Field-level encryption (MultiFernet rotation-ready) and HMAC-SHA256 phone hashing."""
from __future__ import annotations

import hashlib
import hmac

from cryptography.fernet import Fernet, MultiFernet

from ndr_rescue.domain.models import IndianPhone


class FieldCipher:
    """Encrypts PII and tenant API keys at rest with MultiFernet key rotation.

    The first key encrypts new values; all supplied keys can decrypt historical rows.
    """

    def __init__(self, fernet_keys: list[str], phone_hash_pepper: str) -> None:
        clean_keys = [k.strip() for k in fernet_keys if k.strip()]
        if not clean_keys:
            raise ValueError("At least one Fernet key is required for FieldCipher")
        if not phone_hash_pepper or len(phone_hash_pepper) < 16:
            raise ValueError("phone_hash_pepper must be at least 16 characters")
        self._multi = MultiFernet([Fernet(k.encode("ascii")) for k in clean_keys])
        self._pepper = phone_hash_pepper.encode("utf-8")

    @classmethod
    def from_csv_env(cls, keys_csv: str, phone_hash_pepper: str) -> FieldCipher:
        return cls(keys_csv.split(","), phone_hash_pepper)

    def encrypt_text(self, plaintext: str) -> bytes:
        return self._multi.encrypt(plaintext.encode("utf-8"))

    def decrypt_text(self, ciphertext: bytes) -> str:
        return self._multi.decrypt(ciphertext).decode("utf-8")

    def encrypt_optional(self, plaintext: str | None) -> bytes | None:
        if plaintext is None:
            return None
        return self.encrypt_text(plaintext)

    def decrypt_optional(self, ciphertext: bytes | None) -> str | None:
        if ciphertext is None:
            return None
        return self.decrypt_text(ciphertext)

    def hash_phone(self, raw_phone: str) -> str:
        """Compute global live suppression HMAC-SHA256 over normalized 10-digit mobile."""
        normalized = IndianPhone.parse(raw_phone)
        return hmac.new(
            self._pepper,
            normalized.digits_10.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()

    def hash_phone_safe(self, raw_phone: str) -> str:
        """Fallback hash when upstream TMS carries an unexpected phone shape."""
        try:
            return self.hash_phone(raw_phone)
        except ValueError:
            digits = "".join(ch for ch in raw_phone if ch.isascii() and ch.isdigit())
            token = digits if digits else raw_phone.strip()
            return hmac.new(self._pepper, token.encode("utf-8"), hashlib.sha256).hexdigest()

    def phone_last4(self, raw_phone: str) -> str | None:
        try:
            return IndianPhone.parse(raw_phone).last4
        except ValueError:
            return None
