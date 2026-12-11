import httpx
import pytest
import respx

from ksef_hub.ksef import errors
from ksef_hub.ksef.client import KsefClient, ensure_test_environment
from ksef_hub.ksef.ratelimit import SlidingWindowLimiter
from recorded import BASE, body, problem, response


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make_client(sleep: Sleeps | None = None, **kwargs: object) -> KsefClient:
    limiter = SlidingWindowLimiter([(1000, 1.0)])
    return KsefClient(limiter=limiter, sleep=sleep or Sleeps(), **kwargs)  # type: ignore[arg-type]


def test_only_test_environment_is_allowed() -> None:
    assert ensure_test_environment(BASE + "/") == BASE
    for url in ("https://api.ksef.mf.gov.pl/v2", "https://api-demo.ksef.mf.gov.pl/v2"):
        with pytest.raises(ValueError, match="TEST"):
            ensure_test_environment(url)
    with pytest.raises(ValueError):
        KsefClient("https://api.ksef.mf.gov.pl/v2")


@respx.mock
async def test_auth_endpoints_parse_recorded_responses() -> None:
    respx.post(f"{BASE}/auth/challenge").mock(return_value=response("challenge"))
    xades = respx.post(f"{BASE}/auth/xades-signature").mock(return_value=response("xades"))
    status = respx.get(url__regex=rf"{BASE}/auth/rev2/.+").mock(
        return_value=response("auth_status")
    )
    respx.post(f"{BASE}/auth/token/redeem").mock(return_value=response("redeem"))
    async with make_client() as client:
        challenge = await client.auth_challenge()
        assert challenge.challenge == body("challenge")["challenge"]
        init = await client.auth_xades(b"<signed/>")
        assert xades.calls.last.request.headers["Content-Type"] == "application/xml"
        assert xades.calls.last.request.headers["X-Error-Format"] == "problem-details"
        result = await client.auth_status(init.reference_number, init.authentication_token.token)
        assert result.status.code == 200
        assert status.calls.last.request.headers["Authorization"].startswith("Bearer test-jwt")
        tokens = await client.redeem_tokens(init.authentication_token.token)
        assert tokens.access_token.token.startswith("test-jwt")
        assert "test-jwt" not in repr(tokens)  # tokens are excluded from repr


@respx.mock
async def test_session_and_invoice_endpoints() -> None:
    respx.get(f"{BASE}/security/public-key-certificates").mock(return_value=response("public_keys"))
    opened = respx.post(f"{BASE}/sessions/online").mock(return_value=response("open_session"))
    respx.post(url__regex=rf"{BASE}/sessions/online/.+/invoices").mock(
        return_value=response("send_invoice")
    )
    respx.post(url__regex=rf"{BASE}/sessions/online/.+/close").mock(
        return_value=response("close_session")
    )
    respx.get(url__regex=rf"{BASE}/sessions/[^/]+/invoices/[^/]+/upo").mock(
        return_value=response("invoice_upo")
    )
    respx.get(url__regex=rf"{BASE}/sessions/[^/]+/invoices/[^/]+$").mock(
        return_value=response("invoice_status")
    )
    respx.get(url__regex=rf"{BASE}/sessions/[^/]+$").mock(return_value=response("session_status"))
    async with make_client() as client:
        certs = await client.public_key_certificates()
        assert {u for c in certs for u in c.usage} == {
            "KsefTokenEncryption",
            "SymmetricKeyEncryption",
        }
        session = await client.open_online_session("tok", {"encryptedSymmetricKey": "a"})
        sent_body = opened.calls.last.request.content
        assert b'"systemCode":"FA (3)"' in sent_body and b'"schemaVersion":"1-0E"' in sent_body
        sent = await client.send_invoice("tok", session.reference_number, {})
        await client.close_online_session("tok", session.reference_number)
        status = await client.invoice_status("tok", session.reference_number, sent.reference_number)
        assert status.status.code == 200
        assert status.ksef_number == body("invoice_status")["ksefNumber"]
        upo = await client.invoice_upo("tok", session.reference_number, sent.reference_number)
        assert b"Potwierdzenie" in upo
        session_status = await client.session_status("tok", session.reference_number)
        assert session_status.upo is not None and session_status.upo.pages


@respx.mock
async def test_query_metadata_sends_filters_and_paging() -> None:
    route = respx.post(f"{BASE}/invoices/query/metadata").mock(
        return_value=response("query_metadata")
    )
    async with make_client() as client:
        page = await client.query_invoice_metadata("tok", {"subjectType": "Subject2"}, page_size=10)
    assert page.has_more is False and len(page.invoices) == 1
    assert route.calls.last.request.url.params["pageSize"] == "10"


@respx.mock
async def test_bad_request_is_mapped_and_not_retried() -> None:
    route = respx.post(f"{BASE}/invoices/query/metadata").mock(return_value=response("query_bad"))
    sleeps = Sleeps()
    async with make_client(sleeps) as client:
        with pytest.raises(errors.KsefBadRequestError) as info:
            await client.query_invoice_metadata("tok", {"subjectType": "Nope"})
    assert info.value.code == 21001 and not info.value.retryable
    assert "Invalid value" in str(info.value)
    assert route.call_count == 1 and sleeps.calls == []


@respx.mock
async def test_unauthorized_is_mapped() -> None:
    respx.get(url__regex=rf"{BASE}/sessions/.+").mock(return_value=response("unauth"))
    async with make_client() as client:
        with pytest.raises(errors.KsefUnauthorizedError):
            await client.session_status("bad", "ref")


@respx.mock
async def test_invoice_not_available_yet_is_retried() -> None:
    route = respx.get(url__regex=rf"{BASE}/invoices/ksef/.+").mock(
        side_effect=[response("get_invoice"), httpx.Response(200, content=b"<Faktura/>")]
    )
    sleeps = Sleeps()
    async with make_client(sleeps) as client:
        assert await client.get_invoice("tok", "123") == b"<Faktura/>"
    assert route.call_count == 2 and len(sleeps.calls) == 1


@respx.mock
async def test_429_waits_for_retry_after() -> None:
    limited = httpx.Response(
        429,
        headers={"Retry-After": "7"},
        json={"title": "Too Many Requests", "status": 429, "detail": "Przekroczono limit"},
    )
    respx.post(f"{BASE}/auth/challenge").mock(side_effect=[limited, response("challenge")])
    sleeps = Sleeps()
    async with make_client(sleeps) as client:
        await client.auth_challenge()
    assert sleeps.calls == [7.0]


@respx.mock
async def test_server_errors_back_off_exponentially_then_give_up() -> None:
    route = respx.post(f"{BASE}/auth/challenge").mock(return_value=httpx.Response(503))
    sleeps = Sleeps()
    async with make_client(sleeps, max_attempts=4, backoff_base=1.0) as client:
        with pytest.raises(errors.KsefServerError):
            await client.auth_challenge()
    assert route.call_count == 4
    # equal jitter: each delay lies in [base*2^n/2, base*2^n]
    for n, delay in enumerate(sleeps.calls):
        assert 2**n / 2 <= delay <= 2**n


@respx.mock
async def test_network_errors_are_retried() -> None:
    respx.post(f"{BASE}/auth/challenge").mock(
        side_effect=[httpx.ConnectError("down"), response("challenge")]
    )
    async with make_client() as client:
        assert (await client.auth_challenge()).challenge


def test_error_mapping_variants() -> None:
    forbidden = errors.error_from_response(problem(403, reasonCode="missing-permissions"))
    assert isinstance(forbidden, errors.KsefForbiddenError)
    assert "uprawnień" in forbidden.message
    legacy = httpx.Response(
        400,
        json={"exception": {"exceptionDetailList": [{"exceptionCode": 21405, "details": ["x"]}]}},
    )
    mapped = errors.error_from_response(legacy)
    assert mapped.code == 21405 and mapped.details == ["x"]
    legacy_429 = httpx.Response(
        429, json={"status": {"code": 429, "description": "Too Many Requests", "details": ["30 s"]}}
    )
    limited = errors.error_from_response(legacy_429)
    assert isinstance(limited, errors.KsefRateLimitError) and limited.retry_after is None
    assert isinstance(errors.error_from_response(httpx.Response(502)), errors.KsefServerError)
    assert errors.error_from_response(httpx.Response(418, text="teapot")).status_code == 418
