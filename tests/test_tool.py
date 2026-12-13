"""Unit tests for ``PalveronGovernanceTool``.

The Palveron gateway is mocked via a stand-in client object; the tests focus
on decision translation, fail-open vs fail-closed, metadata merging, and
attestation status extraction. No HTTP is performed. Decisions the installed
palveron-sdk may not know yet (ANONYMIZED, REDACTED) are tested here through
the stand-in client; ``test_sdk_integration.py`` runs the real SDK.
"""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from typing import Any

import pytest

from palveron_adk_tool import GovernanceConfig, PalveronGovernanceTool

# ── A minimal in-memory stand-in for the palveron-sdk surface ────────────


@dataclass
class _StubDecision:
    value: str


@dataclass
class _StubFinding:
    policy_id: str


@dataclass
class _StubResponse:
    decision: _StubDecision
    trace_id: str = "tr_stub"
    output: str | None = None
    reason: str | None = None
    findings: list[_StubFinding] = field(default_factory=list)
    flare_status: str = ""


@dataclass(frozen=True)
class _StubVerifyRequest:
    """Same fields as palveron-sdk's frozen ``VerifyRequest`` dataclass: an
    unknown keyword raises ``TypeError`` before anything is sent."""

    prompt: str
    extracted_text: str | None = None
    metadata: dict[str, Any] | None = None
    attachments: Any = None
    context: Any = None


class _StubPalveronError(Exception):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


class _StubClient:
    def __init__(self, response: _StubResponse | Exception):
        self._response = response
        self.last_request: _StubVerifyRequest | None = None

    def verify(self, request: _StubVerifyRequest) -> _StubResponse:
        self.last_request = request
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


@pytest.fixture(autouse=True)
def _install_fake_palveron(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a fake ``palveron`` module so ``_build_request`` can import it."""
    fake = types.ModuleType("palveron")
    fake.VerifyRequest = _StubVerifyRequest  # type: ignore[attr-defined]
    fake.Palveron = lambda **_: None  # type: ignore[attr-defined]
    fake.PalveronError = _StubPalveronError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "palveron", fake)


# ── Tests ─────────────────────────────────────────────────────────────


def _config(**overrides: Any) -> GovernanceConfig:
    base: dict[str, Any] = {
        "api_key": "pv_live_xyz",
        "agent_id": "a-1",
        "metadata": {"source": "flare-ai-kit", "protocol": "sparkdex"},
    }
    base.update(overrides)
    return GovernanceConfig(**base)


def test_decision_allow_passes_through() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("ALLOWED")))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("hello world")
    assert result.decision == "ALLOW"
    assert result.allowed is True


def test_decision_flagged_is_allowed_but_logged() -> None:
    client = _StubClient(
        _StubResponse(decision=_StubDecision("FLAGGED"), reason="advisory.tone")
    )
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("draft tweet")
    assert result.decision == "FLAGGED"
    assert result.allowed is True


def test_decision_blocked_is_blocked() -> None:
    client = _StubClient(
        _StubResponse(
            decision=_StubDecision("BLOCKED"),
            reason="rule.swap_limit",
            findings=[_StubFinding("rule.swap_limit")],
        )
    )
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("Swap 1M FLR -> USDC")
    assert result.decision == "BLOCK"
    assert result.blocked is True
    assert result.checked is True


def test_decision_rate_limited_maps_to_block_and_is_not_checked() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("RATE_LIMITED")))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("anything")
    assert result.decision == "BLOCK"
    assert result.checked is False


def test_decision_pending_approval_maps_to_require_approval() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("PENDING_APPROVAL")))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("high-stakes draft")
    assert result.decision == "REQUIRE_APPROVAL"
    assert result.blocked is True


def test_decision_modified_carries_modified_content() -> None:
    client = _StubClient(
        _StubResponse(
            decision=_StubDecision("MODIFIED"),
            output="my email is <EMAIL>",
            findings=[_StubFinding("pii.email")],
        )
    )
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("my email is alice@example.com")
    assert result.decision == "MODIFY"
    assert result.modified_content == "my email is <EMAIL>"


def test_modified_content_cleared_when_not_modify() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("ALLOWED"), output="ignored"))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("hello")
    assert result.modified_content is None


def test_unknown_decision_fails_closed() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("WHATEVER")))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("hello")
    assert result.decision == "BLOCK"


@pytest.mark.parametrize("decision", ["ANONYMIZED", "REDACTED"])
def test_masking_decisions_are_their_own_decision(decision: str) -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision(decision), output="Kontakt [EMAIL_1]"))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("Kontakt alice@example.com")
    assert result.decision == decision
    assert result.modified_content == "Kontakt [EMAIL_1]"
    assert result.masked is True
    assert result.allowed is False
    assert result.blocked is False
    assert result.checked is True


def test_sdk_error_decision_is_block_without_content() -> None:
    # palveron-sdk 1.1.0 reports ANONYMIZED / REDACTED as Decision.ERROR.
    client = _StubClient(_StubResponse(decision=_StubDecision("ERROR"), output="Kontakt [EMAIL_1]"))
    tool = PalveronGovernanceTool(_config(), client=client)
    result = tool.verify("Kontakt alice@example.com")
    assert result.decision == "BLOCK"
    assert result.modified_content is None


@pytest.mark.parametrize("code", ["TIMEOUT", "NETWORK_ERROR", "CIRCUIT_OPEN", "SERVER_ERROR", "MAX_RETRIES"])
def test_fail_open_allows_unreachable_gateway_visibly_unchecked(code: str) -> None:
    client = _StubClient(_StubPalveronError("Network error", code=code))
    tool = PalveronGovernanceTool(_config(fail_open=True), client=client)
    result = tool.verify("hello")
    assert result.decision == "ALLOW"
    assert result.checked is False
    assert result.reason is not None
    assert result.reason.startswith("gateway_error: not checked")


def test_fail_closed_blocks_unreachable_gateway() -> None:
    client = _StubClient(_StubPalveronError("Network error", code="NETWORK_ERROR"))
    tool = PalveronGovernanceTool(_config(fail_open=False), client=client)
    result = tool.verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.reason and result.reason.startswith("gateway_error: not checked")


@pytest.mark.parametrize("code", ["AUTHENTICATION_FAILED", "VALIDATION_ERROR", "CLIENT_ERROR"])
def test_rejected_request_is_block_even_with_fail_open(code: str) -> None:
    client = _StubClient(_StubPalveronError("rejected", code=code))
    tool = PalveronGovernanceTool(_config(fail_open=True), client=client)
    result = tool.verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False


def test_programming_error_in_client_is_block_even_with_fail_open() -> None:
    client = _StubClient(RuntimeError("bug"))
    tool = PalveronGovernanceTool(_config(fail_open=True), client=client)
    result = tool.verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False


def test_error_before_sending_is_block_even_with_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    # The 1.1.0 defect: an unknown VerifyRequest field raised TypeError before
    # sending, and fail_open turned it into ALLOW.
    client = _StubClient(_StubResponse(decision=_StubDecision("PASSED")))
    tool = PalveronGovernanceTool(_config(fail_open=True), client=client)

    def broken(self: PalveronGovernanceTool, content: str, metadata: dict[str, Any]) -> Any:
        return _StubVerifyRequest(prompt=content, agent_external_id="a-1")  # type: ignore[call-arg]

    monkeypatch.setattr(PalveronGovernanceTool, "_build_request", broken)
    result = tool.verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.reason and result.reason.startswith("client_error: not checked")
    assert client.last_request is None  # nothing was sent


def test_metadata_is_merged_per_call() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("ALLOWED")))
    tool = PalveronGovernanceTool(_config(), client=client)
    tool.verify("hello", metadata={"hop": "pre_quote"})
    assert client.last_request is not None
    assert client.last_request.metadata["source"] == "flare-ai-kit"
    assert client.last_request.metadata["protocol"] == "sparkdex"
    assert client.last_request.metadata["hop"] == "pre_quote"


def test_agent_id_is_sent_as_metadata() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("PASSED")))
    tool = PalveronGovernanceTool(_config(agent_id="agent-007"), client=client)
    result = tool.verify("hello", metadata={"agent_id": "other", "hop": "pre_quote"})
    assert result.decision == "ALLOW"
    assert client.last_request is not None
    assert client.last_request.metadata is not None
    assert client.last_request.metadata["agent_id"] == "agent-007"
    assert client.last_request.metadata["hop"] == "pre_quote"


def test_without_agent_id_no_agent_key_is_added() -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("PASSED")))
    tool = PalveronGovernanceTool(_config(agent_id=None), client=client)
    tool.verify("hello")
    assert client.last_request is not None
    assert client.last_request.metadata is not None
    assert "agent_id" not in client.last_request.metadata


@pytest.mark.parametrize("state", ["PENDING", "ANCHORED", "LOCAL_ONLY", "FAILED", "SKIPPED"])
def test_attestation_status_from_flare_status(state: str) -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("PASSED"), flare_status=state))
    tool = PalveronGovernanceTool(_config(), client=client)
    assert tool.verify("hello").attestation_status == state


@pytest.mark.parametrize("value", ["", "SOMETHING_NEW"])
def test_attestation_status_unknown_is_none_not_pending(value: str) -> None:
    client = _StubClient(_StubResponse(decision=_StubDecision("PASSED"), flare_status=value))
    tool = PalveronGovernanceTool(_config(), client=client)
    assert tool.verify("hello").attestation_status is None


def test_policy_violations_are_not_reported_not_empty() -> None:
    response = _StubResponse(decision=_StubDecision("BLOCKED"), findings=[_StubFinding("rule.x")])
    tool = PalveronGovernanceTool(_config(), client=_StubClient(response))
    result = tool.verify("hello")
    assert result.policy_violations is None


# ── checked: only a readable verdict of the gateway (E1) ──────────────────

# Every verdict value /api/v1/verify sends, plus the ALLOWED alias, and the
# action the tool maps it to.
_GATEWAY_VERDICTS = {
    "PASSED": "ALLOW",
    "ALLOWED": "ALLOW",
    "FLAGGED": "FLAGGED",
    "MODIFIED": "MODIFY",
    "ANONYMIZED": "ANONYMIZED",
    "REDACTED": "REDACTED",
    "BLOCKED": "BLOCK",
    "PENDING_APPROVAL": "REQUIRE_APPROVAL",
}


@pytest.mark.parametrize("value", sorted(_GATEWAY_VERDICTS))
def test_every_gateway_verdict_is_checked(value: str) -> None:
    # Counter-player of the no-verdict cases below.
    response = _StubResponse(decision=_StubDecision(value), output="masked", reason="rule")
    result = PalveronGovernanceTool(_config(), client=_StubClient(response)).verify("hello")
    assert result.decision == _GATEWAY_VERDICTS[value]
    assert result.checked is True
    assert result.reason == "rule"


@pytest.mark.parametrize(
    "value", ["ERROR", "RATE_LIMITED", "FUTURE_VARIANT_X", "", "POLICY_CHANGE", "ALLOW", "PASS", "MODIFY"]
)
def test_an_answer_that_is_no_verdict_is_block_and_not_checked(value: str) -> None:
    response = _StubResponse(decision=_StubDecision(value), output="x")
    result = PalveronGovernanceTool(_config(fail_open=True), client=_StubClient(response)).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.modified_content is None
    assert result.reason is not None
    assert result.reason.startswith("gateway_error: not checked:")
    assert f"decision {value or 'none'}" in result.reason


@pytest.mark.parametrize("trace", ["", None, 17])
def test_a_verdict_value_without_its_trace_is_not_checked(trace: Any) -> None:
    # palveron-sdk 1.1.0 synthesises BLOCKED from a 403 without a decision.
    response = _StubResponse(decision=_StubDecision("BLOCKED"), trace_id=trace)
    result = PalveronGovernanceTool(_config(), client=_StubClient(response)).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.trace_id == ""


def test_a_masked_verdict_with_unreadable_text_is_not_checked() -> None:
    response = _StubResponse(decision=_StubDecision("ANONYMIZED"), output={"text": "x"})  # type: ignore[arg-type]
    result = PalveronGovernanceTool(_config(), client=_StubClient(response)).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert result.modified_content is None
    assert result.reason is not None
    assert "masked text in the answer is not readable" in result.reason


# ── an error body never makes verify() raise (E2) ─────────────────────────


def test_structured_error_reason_is_text_and_block() -> None:
    error = {"code": "forbidden", "message": "Not allowed", "request_id": "req-9"}
    response = _StubResponse(decision=_StubDecision("BLOCKED"), trace_id="", reason=error)  # type: ignore[arg-type]
    result = PalveronGovernanceTool(_config(fail_open=True), client=_StubClient(response)).verify("hello")
    assert result.decision == "BLOCK"
    assert result.checked is False
    assert isinstance(result.reason, str)
    assert result.reason.startswith("gateway_error: not checked: Not allowed (code: forbidden, request_id: req-9)")


@pytest.mark.parametrize(
    ("reason", "text"),
    [
        ({"code": "forbidden"}, "code: forbidden"),
        ({"message": "Nope"}, "Nope"),
        ({"message": "Nope", "field": "prompt"}, '{"field": "prompt", "message": "Nope"}'),
        (["a", 1], '["a", 1]'),
        (42, "42"),
    ],
)
def test_any_non_text_reason_becomes_text_without_losing_parts(reason: Any, text: str) -> None:
    response = _StubResponse(decision=_StubDecision("ERROR"), reason=reason)
    result = PalveronGovernanceTool(_config(), client=_StubClient(response)).verify("hello")
    assert result.checked is False
    assert result.reason == f"gateway_error: not checked: {text} (decision ERROR)"


def test_an_empty_answer_names_that_it_carries_no_verdict() -> None:
    response = _StubResponse(decision=_StubDecision("BLOCKED"), trace_id="", reason={})  # type: ignore[arg-type]
    result = PalveronGovernanceTool(_config(), client=_StubClient(response)).verify("hello")
    assert result.reason == "gateway_error: not checked: the answer carries no verdict (decision BLOCKED)"
