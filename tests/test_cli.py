from pathlib import Path

import pytest
from cryptography import x509

from ksef_hub.cli import main
from ksef_hub.ksef.certs import load_pem


def test_make_test_cert_writes_files_without_printing_the_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["make-test-cert", "--nip", "5260250274", "--out", str(tmp_path)]) == 0
    cert = (tmp_path / "ksef-test-cert.pem").read_bytes()
    key = (tmp_path / "ksef-test-key.pem").read_bytes()
    credentials = load_pem(cert, key)
    subject = x509.load_pem_x509_certificate(cert).subject.rfc4514_string()
    assert "VATPL-5260250274" in subject
    assert credentials is not None
    out = capsys.readouterr().out
    assert "PRIVATE KEY" not in out and "KSEFHUB_KSEF_NIP=5260250274" in out


def test_make_test_cert_rejects_invalid_nip(tmp_path: Path) -> None:
    assert main(["make-test-cert", "--nip", "1234567890", "--out", str(tmp_path)]) == 2


def test_check_ksef_without_certificate_reports_simulator(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["check-ksef"]) == 1
    assert "symulatora" in capsys.readouterr().out


def test_wait_for_db_sees_the_migrated_test_database(migrated_db: str) -> None:
    assert main(["wait-for-db", "--migrated", "--timeout", "10"]) == 0


def test_wait_for_db_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    from ksef_hub.config import get_settings

    monkeypatch.setattr(get_settings(), "database_url", "postgresql+asyncpg://x:y@127.0.0.1:1/none")
    assert main(["wait-for-db", "--timeout", "1"]) == 1
