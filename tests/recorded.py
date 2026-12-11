"""Recorded, anonymized KSeF TEST responses (tests/fixtures/ksef, recorded 2026-12-11)."""

import json
from pathlib import Path
from typing import Any

import httpx

FIXTURES = Path(__file__).parent / "fixtures" / "ksef"
BASE = "https://api-test.ksef.mf.gov.pl/v2"


def entry(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data


def response(name: str) -> httpx.Response:
    data = entry(name)
    return httpx.Response(
        data["status"], headers=data["headers"], content=data["body"].encode("utf-8")
    )


def body(name: str) -> Any:
    return json.loads(entry(name)["body"])


def problem(status: int, code: int | None = None, **extra: Any) -> httpx.Response:
    payload: dict[str, Any] = {"title": "x", "status": status, "detail": "detail", **extra}
    if code is not None:
        payload["errors"] = [{"code": code, "description": "desc", "details": ["d1"]}]
    return httpx.Response(status, json=payload, headers=extra.pop("headers", None))
