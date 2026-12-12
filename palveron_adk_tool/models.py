"""Pydantic models for palveron-adk-tool.

These types are returned to the Google ADK runtime when the agent calls the
``palveron_governance`` tool, and consumed by callers that configure the tool.
They wrap the Palveron ``/api/v1/verify`` decision surface in a stable,
typed shape that is forward-compatible with new decision values from the
gateway.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["ALLOW", "BLOCK", "MODIFY", "ANONYMIZED", "REDACTED", "REQUIRE_APPROVAL", "FLAGGED"]
"""Action-oriented decisions the tool returns.

The Palveron gateway answers ``/api/v1/verify`` with ``PASSED``, ``MODIFIED``,
``ANONYMIZED``, ``REDACTED``, ``FLAGGED``, ``PENDING_APPROVAL`` or ``BLOCKED``;
the SDK adds ``RATE_LIMITED`` for an HTTP 429. The tool maps them to:

* ``ALLOW``            — proceed
* ``FLAGGED``          — proceed, a rule flagged the content
* ``MODIFY``           — a rule masked or rewrote the content; use ``modified_content``
* ``ANONYMIZED``       — Palveron's built-in protection masked personal data;
                          use ``modified_content``
* ``REDACTED``         — Palveron's built-in protection masked a credential;
                          use ``modified_content``
* ``BLOCK``            — do not proceed (covers gateway ``BLOCKED`` and every
                          answer that is no verdict — ``RATE_LIMITED``, the
                          SDK's ``ERROR``, an unknown value, an empty or error
                          body — and every error; ``reason`` carries the detail)
* ``REQUIRE_APPROVAL`` — pause and route to human review

``ANONYMIZED`` and ``REDACTED`` need ``palveron-sdk`` 1.2.0 or newer. With
``palveron-sdk`` 1.1.0 the SDK reports both as ``ERROR``, and the tool returns
``BLOCK`` for them (no masked content).
"""

AttestationStatus = Literal["PENDING", "ANCHORED", "LOCAL_ONLY", "FAILED", "SKIPPED"]
"""The gateway's anchoring state of the trace (``flare_status`` of the answer).

* ``PENDING``    — the gateway will anchor it on Flare; when is not stated
* ``ANCHORED``   — anchored
* ``LOCAL_ONLY`` — not anchored (anchoring is not active for this trace)
* ``FAILED`` / ``SKIPPED`` — anchoring failed / was skipped
"""


class GovernanceConfig(BaseModel):
    """Configuration for :class:`PalveronGovernanceTool`.

    The configuration is constructed once per agent and bound to the tool
    instance. Per-call metadata (such as a draft transaction hash) is passed
    through the tool's ``metadata`` argument at call time.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    api_key: str = Field(
        ...,
        description="Palveron API key (pv_live_...). Load from a secret manager; never hardcode.",
    )
    base_url: str = Field(
        default="https://gateway.palveron.com",
        description="Palveron gateway base URL. Override for on-prem or regional deployments.",
    )
    fail_open: bool = Field(
        default=True,
        description=(
            "Applies only when the gateway cannot be reached or answers with a server error (timeout, "
            "network error, open circuit, any gateway 5xx — including a 503 when the gateway could not "
            "record the trace). True: the content goes through unchecked — the result is ALLOW with "
            "checked=False and reason 'gateway_error: not checked ...'. False: the result is BLOCK. "
            "Every other error (a rejected request, an answer that is no verdict, a programming error "
            "before sending) is always BLOCK. Regulated deployments (DORA, healthcare) should set False."
        ),
    )
    timeout_seconds: float = Field(
        default=5.0,
        gt=0.0,
        description="HTTP timeout for the /api/v1/verify call.",
    )
    agent_id: str | None = Field(
        default=None,
        description=(
            "Identifier of the agent registered in your Palveron project. Sent as metadata['agent_id'] "
            "on every request, so the gateway assigns the trace to that agent; it overrides an "
            "'agent_id' key in the metadata."
        ),
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Base metadata attached to every verify request (merged with per-call metadata). "
            'Recommended keys: {"source": "flare-ai-kit", "engine": "ecosystem", "protocol": "sparkdex"}.'
        ),
    )


class GovernanceResult(BaseModel):
    """Result returned by the ``palveron_governance`` tool to the ADK agent.

    The agent inspects ``decision`` and branches:

    * ``ALLOW`` / ``FLAGGED``                — proceed
    * ``MODIFY`` / ``ANONYMIZED`` / ``REDACTED`` — use ``modified_content`` in place of the original
    * ``BLOCK``                              — do not proceed; ``reason`` explains why
    * ``REQUIRE_APPROVAL``                   — pause; route ``trace_id`` to human review queue

    ``checked`` is True exactly when the gateway returned a readable verdict on
    this content; otherwise ``decision`` is ``BLOCK`` — or ``ALLOW`` under
    ``fail_open`` — and visibly unchecked.
    """

    model_config = ConfigDict(extra="forbid")

    decision: Decision = Field(
        ...,
        description=(
            "Action-oriented decision: ALLOW, BLOCK, MODIFY, ANONYMIZED, REDACTED, REQUIRE_APPROVAL, or FLAGGED."
        ),
    )
    trace_id: str = Field(
        ...,
        description="Stable trace identifier. Use for audit lookup and human-review routing.",
    )
    modified_content: str | None = Field(
        default=None,
        description=(
            "Present when decision is MODIFY, ANONYMIZED or REDACTED: the masked text to use in place "
            "of the original."
        ),
    )
    reason: str | None = Field(
        default=None,
        description="Short human-readable reason. Use for logging only; never feed back into the model as instruction.",
    )
    checked: bool = Field(
        default=False,
        description=(
            "True exactly when the gateway returned a readable verdict on this content (PASSED, "
            "ALLOWED, FLAGGED, MODIFIED, ANONYMIZED, REDACTED, PENDING_APPROVAL or BLOCKED, with its "
            "trace_id). False for every other outcome (the SDK's ERROR or an unknown value, an empty or "
            "error body, rate limit, gateway not reachable, request rejected, error before sending); "
            "then 'decision' is a fallback, not a check result."
        ),
    )
    policy_violations: list[str] | None = Field(
        default=None,
        description=(
            "Not available: the verify answer the SDK reads names no policy IDs. None means "
            "'not reported', never 'no rule fired'. See the trace in the Palveron dashboard."
        ),
    )
    attestation_status: AttestationStatus | None = Field(
        default=None,
        description=(
            "The gateway's anchoring state of the trace at answer time (flare_status). "
            "None when the answer carries no known state."
        ),
    )

    @property
    def allowed(self) -> bool:
        """True when the agent should proceed (covers ALLOW and FLAGGED)."""
        return self.decision in ("ALLOW", "FLAGGED")

    @property
    def masked(self) -> bool:
        """True when ``modified_content`` must replace the original (MODIFY, ANONYMIZED, REDACTED)."""
        return self.decision in ("MODIFY", "ANONYMIZED", "REDACTED")

    @property
    def blocked(self) -> bool:
        """True when the agent must not proceed."""
        return self.decision in ("BLOCK", "REQUIRE_APPROVAL")
