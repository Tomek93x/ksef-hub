"""Client-side encryption required by KSeF 2.0 (docs: sesja-interaktywna.md, uwierzytelnianie.md).

- Invoice content: AES-256-CBC with PKCS#7 padding, a fresh 32-byte key and 16-byte IV per session.
- The symmetric key: RSAES-OAEP (MGF1 with SHA-256, SHA-256 digest) with the Ministry of Finance
  public key whose certificate has usage ``SymmetricKeyEncryption``.
- Hashes sent next to the content: SHA-256, Base64-encoded.
"""

import base64
import hashlib
import os
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.padding import MGF1, OAEP
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

AES_KEY_BYTES = 32
AES_IV_BYTES = 16


@dataclass(frozen=True)
class FileMetadata:
    sha256_b64: str
    size: int


@dataclass(frozen=True)
class SessionKey:
    """A symmetric key for one interactive session (never logged, never stored)."""

    key: bytes
    iv: bytes

    def __repr__(self) -> str:  # keep the key out of logs and tracebacks
        return "SessionKey(<redacted>)"

    @classmethod
    def generate(cls) -> "SessionKey":
        return cls(key=os.urandom(AES_KEY_BYTES), iv=os.urandom(AES_IV_BYTES))


@dataclass(frozen=True)
class EncryptionInfo:
    """The ``encryption`` object of ``POST /sessions/online``."""

    encrypted_symmetric_key: str
    initialization_vector: str
    public_key_id: str | None = None

    def to_api(self) -> dict[str, str]:
        body = {
            "encryptedSymmetricKey": self.encrypted_symmetric_key,
            "initializationVector": self.initialization_vector,
        }
        if self.public_key_id:
            body["publicKeyId"] = self.public_key_id
        return body


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def sha256_b64(data: bytes) -> str:
    return b64(hashlib.sha256(data).digest())


def metadata(data: bytes) -> FileMetadata:
    return FileMetadata(sha256_b64=sha256_b64(data), size=len(data))


def aes_encrypt(data: bytes, key: SessionKey) -> bytes:
    padder = padding.PKCS7(algorithms.AES.block_size).padder()
    padded = padder.update(data) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key.key), modes.CBC(key.iv)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def aes_decrypt(data: bytes, key: SessionKey) -> bytes:
    decryptor = Cipher(algorithms.AES(key.key), modes.CBC(key.iv)).decryptor()
    padded = decryptor.update(data) + decryptor.finalize()
    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


def load_public_certificate(der_b64: str) -> x509.Certificate:
    return x509.load_der_x509_certificate(base64.b64decode(der_b64))


def public_key_id(cert: x509.Certificate) -> str:
    """SHA-256 of the DER SubjectPublicKeyInfo, Base64 (how KSeF names the key)."""
    spki = cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return sha256_b64(spki)


def rsa_oaep_encrypt(data: bytes, cert: x509.Certificate) -> bytes:
    key = cert.public_key()
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("KSeF encryption certificate does not hold an RSA key")
    return key.encrypt(
        data, OAEP(mgf=MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    )


def encryption_info(key: SessionKey, cert: x509.Certificate) -> EncryptionInfo:
    return EncryptionInfo(
        encrypted_symmetric_key=b64(rsa_oaep_encrypt(key.key, cert)),
        initialization_vector=b64(key.iv),
        public_key_id=public_key_id(cert),
    )
