import base64
import hashlib

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.padding import MGF1, OAEP
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import Encoding

from ksef_hub.ksef import crypto
from ksef_hub.ksef.certs import self_signed_seal


def test_aes_roundtrip_and_padding() -> None:
    key = crypto.SessionKey.generate()
    assert len(key.key) == 32 and len(key.iv) == 16
    for size in (0, 1, 15, 16, 17, 1000):
        data = bytes(range(256)) * 4
        data = data[:size]
        encrypted = crypto.aes_encrypt(data, key)
        assert len(encrypted) % 16 == 0 and len(encrypted) > size
        assert crypto.aes_decrypt(encrypted, key) == data


def test_session_key_is_not_printed() -> None:
    key = crypto.SessionKey.generate()
    assert key.key.hex() not in repr(key)


def test_metadata_is_base64_sha256() -> None:
    meta = crypto.metadata(b"abc")
    assert meta.size == 3
    assert base64.b64decode(meta.sha256_b64) == hashlib.sha256(b"abc").digest()


def test_encryption_info_decrypts_with_the_private_key() -> None:
    creds = self_signed_seal("5260250274", "MF test")  # stands in for the MF certificate
    der = base64.b64encode(creds.certificate.public_bytes(Encoding.DER)).decode()
    cert = crypto.load_public_certificate(der)
    key = crypto.SessionKey.generate()
    info = crypto.encryption_info(key, cert)
    private = creds.private_key
    assert isinstance(private, RSAPrivateKey)
    plain = private.decrypt(
        base64.b64decode(info.encrypted_symmetric_key),
        OAEP(mgf=MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    assert plain == key.key
    assert base64.b64decode(info.initialization_vector) == key.iv
    assert info.to_api()["publicKeyId"] == crypto.public_key_id(cert)
