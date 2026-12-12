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

    if hasattr(palveron.Decision, decision):  # palveron-sdk >= 1.2.0
        assert result.decision == decision
        assert result.modified_content == "Kontakt [EMAIL_1]"
    else:  # palveron-sdk 1.1.0 reports the value as ERROR
        assert result.decision == "BLOCK"
        assert result.modified_content is None
