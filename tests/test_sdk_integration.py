"""``PalveronGovernanceTool`` with the installed, real ``palveron-sdk``.

Only the HTTP transport is replaced (``httpx.MockTransport``); request
building, the SDK's error handling and decision parsing run as shipped. CI
installs ``palveron-sdk`` from PyPI, so these tests hold the tool against the
published SDK (1.1.0) and, run locally against a newer SDK, against that one.
No real gateway is called.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import palveron
import pytest

from palveron_adk_tool import GovernanceConfig, PalveronGovernanceTool

BASE = "https://gw.test"

# palveron-sdk 1.2.0 knows ANONYMIZED/REDACTED and reads a 200 without a
# decision as ERROR; 1.1.0 (the published minimum) does neither.
_SDK_KNOWS_MASKING = hasattr(palveron.Decision, "ANONYMIZED")


def _answer(decision: str, output: str = "") -> dict[str, Any]:
    return {
        "decision": decision,
        "output": output,
        "reason": "r",
        "trace_id": "tr_real",
        "integrity_hash": "h",
        "flare_status": "PENDING",
        "should_anchor": True,
    }


def _tool(handler: Callable[[httpx.Request], httpx.Response], **config: Any) -> PalveronGovernanceTool:
    client = palveron.Palveron(api_key="pv_live_test", base_url=BASE, timeout=1.0, max_retries=0)
    client._client = httpx.Client(base_url=BASE, transport=httpx.MockTransport(handler))
    settings: dict[str, Any] = {"api_key": "pv_live_test", "base_url": BASE, **config}
    return PalveronGovernanceTool(GovernanceConfig(**settings), client=client)


def test_agent_id_call_reaches_the_gateway_once_with_metadata_agent_id() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_answer("PASSED", "hello"))

    tool = _tool(handler, agent_id="flare-defi-agent-001", metadata={"source": "flare-ai-kit"})
    result = tool.verify("hello")

    assert len(seen) == 1
    assert seen[0]["metadata"] == {"source": "flare-ai-kit", "agent_id": "flare-defi-agent-001"}
    assert result.decision == "ALLOW"
    assert result.checked is True
    assert result.trace_id == "tr_real"
    assert result.attestation_status == "PENDING"


def test_error_before_sending_is_block_with_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    # The 1.1.0 defect with the real SDK: an unknown VerifyRequest field.
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_answer("PASSED"))

    def broken(self: PalveronGovernanceTool, content: str, metadata: dict[str, Any]) -> Any:
        return palveron.VerifyRequest(prompt=content, agent_external_id="x")

    monkeypatch.setattr(PalveronGovernanceTool, "_build_request", broken)
    result = _tool(handler, agent_id="a-1", fail_open=True).verify("hello")

    assert calls == []
    assert result.decision == "BLOCK"
    assert result.checked is False


def test_network_error_with_fail_open_is_allow_visibly_unchecked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result = _tool(handler, fail_open=True).verify("hello")

    assert result.decision == "ALLOW"
    assert result.checked is False
    assert result.trace_id == ""
    assert result.reason is not None
    assert result.reason.startswith("gateway_error: not checked")


def test_network_error_with_fail_closed_is_block() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result = _tool(handler, fail_open=False).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False


def test_rejected_api_key_is_block_with_fail_open() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "no"}})

    result = _tool(handler, fail_open=True).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False


@pytest.mark.parametrize("decision", ["ANONYMIZED", "REDACTED"])
def test_masking_decision_follows_the_installed_sdk(decision: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_answer(decision, "Kontakt [EMAIL_1]"))

    result = _tool(handler).verify("Kontakt alice@example.com")

    if _SDK_KNOWS_MASKING:  # palveron-sdk >= 1.2.0
        assert result.decision == decision
        assert result.modified_content == "Kontakt [EMAIL_1]"
        assert result.checked is True
    else:  # palveron-sdk 1.1.0 reports the value as ERROR: no verdict
        assert result.decision == "BLOCK"
        assert result.modified_content is None
        assert result.checked is False


# ── E1: checked only for a readable verdict, with the installed SDK ─────


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, {"decision": "ERROR", "trace_id": "tr_real"}),
        (403, {"decision": "ERROR", "trace_id": "tr_real"}),
        (200, {"decision": "FUTURE_VARIANT_X", "trace_id": "tr_real"}),
        (403, {}),
        (429, {"error": "Rate limit exceeded"}),
        (202, {}),
    ],
)
def test_an_answer_that_is_no_verdict_is_block_and_not_checked(status: int, body: dict[str, Any]) -> None:
    result = _tool(lambda request: httpx.Response(status, json=body), fail_open=True).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.reason is not None
    assert result.reason.startswith("gateway_error: not checked:")
    assert f"HTTP {status}" in result.reason


@pytest.mark.parametrize(("value", "status", "action"), [("PASSED", 200, "ALLOW"), ("BLOCKED", 403, "BLOCK")])
def test_a_gateway_verdict_is_checked(value: str, status: int, action: str) -> None:
    # Counter-player of the no-verdict answers above.
    result = _tool(lambda request: httpx.Response(status, json=_answer(value, "x"))).verify("hello")
    assert result.decision == action
    assert result.checked is True
    assert result.trace_id == "tr_real"


# ── E2: an error body never makes verify() raise ─────────────────────────


@pytest.mark.parametrize("fail_open", [True, False])
def test_403_structured_error_body_is_block_with_text_reason(fail_open: bool) -> None:
    body = {"error": {"code": "forbidden", "message": "Not allowed", "request_id": "req-9"}}
    result = _tool(lambda request: httpx.Response(403, json=body), fail_open=fail_open).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert isinstance(result.reason, str)
    assert result.reason == (
        "gateway_error: not checked: Not allowed (code: forbidden, request_id: req-9) (decision BLOCKED, HTTP 403)"
    )


def test_403_legacy_error_body_is_block_with_text_reason() -> None:
    result = _tool(lambda request: httpx.Response(403, json={"error": "Forbidden"})).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.reason == "gateway_error: not checked: Forbidden (decision BLOCKED, HTTP 403)"


# ── E3: a 200 without a decision is never a pass ─────────────────────────


def test_200_without_any_verdict_field_is_block_and_not_checked() -> None:
    result = _tool(lambda request: httpx.Response(200, json={"status": "ok"}), fail_open=True).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False


@pytest.mark.skipif(
    not _SDK_KNOWS_MASKING,
    reason="palveron-sdk 1.1.0 reads a 200 without decision as PASSED; fixed in palveron-sdk 1.2.0 (E3)",
)
def test_200_without_decision_but_with_a_trace_is_not_a_pass() -> None:
    result = _tool(lambda request: httpx.Response(200, json={"trace_id": "tr_x"}), fail_open=True).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False


# ── E5: fail_open lets content through unchecked on a server error ───────


def test_503_with_fail_open_is_allow_unchecked_and_fail_closed_blocks() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    opened = _tool(handler, fail_open=True).verify("hello")
    assert opened.decision == "ALLOW"
    assert opened.checked is False
    closed = _tool(handler, fail_open=False).verify("hello")
    assert closed.decision == "BLOCK"
    assert closed.checked is False
