# palveron-adk-tool

**AI Governance for Flare Agents** — policy enforcement, PII detection, and blockchain attestation for [flare-ai-kit](https://github.com/flare-foundation/flare-ai-kit) agents, exposed as a Google Agent Development Kit (ADK) `FunctionTool`.

[![PyPI](https://img.shields.io/pypi/v/palveron-adk-tool.svg?style=flat-square)](https://pypi.org/project/palveron-adk-tool/)
[![Python](https://img.shields.io/pypi/pyversions/palveron-adk-tool.svg?style=flat-square)](https://pypi.org/project/palveron-adk-tool/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg?style=flat-square)](https://opensource.org/licenses/MIT)
[![Flare Compatible](https://img.shields.io/badge/flare--ai--kit-compatible-e62058?style=flat-square)](https://github.com/flare-foundation/flare-ai-kit)

---

## Why Governance for Flare Agents?

flare-ai-kit ships agents inside Intel TDX with remote attestation. That guarantees **code integrity** — the binary that ran is the binary you signed off on. It does *not* constrain **what the agent says or does** inside that trusted boundary. Personal data in a tool result, a credential in a draft, a post your own rules forbid — those are governance concerns. This package lets your agent ask Palveron, on demand, whether a specific piece of content is allowed to go out.

## Installation

```bash
pip install palveron-adk-tool
```

## Quick Start

```python
import os
from google.adk.agents import LlmAgent
from palveron_adk_tool import PalveronGovernanceTool, GovernanceConfig

governance_tool = PalveronGovernanceTool(GovernanceConfig(
    api_key=os.environ["PALVERON_API_KEY"],
    agent_id="flare-defi-agent-001",
    metadata={"source": "flare-ai-kit", "protocol": "sparkdex"},
))

agent = LlmAgent(
    name="governed_flare_agent",
    model="gemini-2.0-flash",
    tools=[governance_tool.as_tool(), ftso_get_price, sparkdex_build_tx],
    instruction=(
        "Before any DeFi action, call palveron_governance(content=...) "
        "and only proceed if decision is 'ALLOW' or 'FLAGGED'."
    ),
)
```

The agent now has a `palveron_governance` tool it can call during reasoning. Every call returns a typed `GovernanceResult` with a decision, a `trace_id`, `checked` (whether the gateway returned a verdict), and `attestation_status` — the gateway's anchoring state of the trace at answer time (`PENDING`, `ANCHORED`, `LOCAL_ONLY`, `FAILED`, `SKIPPED`, or `None` when unknown). When Flare anchoring is active for your project, the gateway anchors traces on the Flare network set there (Coston2 by default) at the interval set there.

## Architecture

```
┌────────────────────────────────────────────────────────────────┐
│                  Flare AI Kit Agent (TDX)                      │
│                                                                │
│   ┌──────────────────────────────────────────────────────────┐ │
│   │   Google ADK LlmAgent                                    │ │
│   │                                                          │ │
│   │   tools = [palveron_governance, ftso, sparkdex, ...]     │ │
│   └────────────┬─────────────────────────────────────────────┘ │
│                │                                               │
│                ▼  agent decides when to verify                 │
│   ┌──────────────────────────────────────────────────────────┐ │
│   │   PalveronGovernanceTool  (this package)                 │ │
│   └────────────┬─────────────────────────────────────────────┘ │
└────────────────┼───────────────────────────────────────────────┘
                 │  POST /api/v1/verify
                 ▼
       ┌──────────────────────────┐
       │  Palveron Gateway (NGE)  │  decision + trace_id
       └────────────┬─────────────┘
                    │ if anchoring is active
                    │ for the project
                    ▼
       ┌──────────────────────────┐
       │  Palveron Notary on the  │
       │  Flare network set there │
       └──────────────────────────┘
```

## Use Cases

### DeFi (SparkDEX / OpenOcean)
Verify draft swap transactions before signing and mask personal data on user-facing receipts. Palveron ships no trading limits; a limit on what the agent may trade is a rule you create in your Palveron project. See [`examples/defi_trading_agent.py`](examples/defi_trading_agent.py) for a three-hop governed swap flow.

### Social (X / Telegram / Farcaster / Slack)
Check drafts before posting. Personal data and credentials are masked by Palveron's built-in protection (`ANONYMIZED` / `REDACTED`, post `modified_content`); anything else a post must not contain, such as investment advice, is a rule you create in your Palveron project, answering `BLOCK`, `REQUIRE_APPROVAL`, `MODIFY` or `FLAGGED` as you set it. See [`examples/social_agent.py`](examples/social_agent.py).

### RAG over Flare Developer Hub
Govern *retrieved* documents — a Qdrant index that mixes public docs with internal runbooks needs PII detection on the retrieval result, not on the prompt. Pair `palveron-adk-tool` with `palveron-google-adk`'s `after_tool_callback` for this.

### FDC (Web2Json / EVMTransaction)
Send attestation requests through the tool before they reach the verifier round: credentials in headers or body come back masked (`REDACTED`); which attestation types and source URLs are allowed is a rule you create in your Palveron project.

## Configuration

```python
GovernanceConfig(
    api_key="pv_live_...",                 # required; load from secret manager
    base_url="https://gateway.palveron.com",
    fail_open=True,                        # unreachable gateway or 5xx → ALLOW unchecked; False → DORA/healthcare
    timeout_seconds=5.0,
    agent_id="flare-defi-agent-001",
    metadata={"source": "flare-ai-kit", "protocol": "sparkdex"},
)
```

`agent_id` is sent as `metadata["agent_id"]`, so the gateway assigns the trace to that agent of your project (it overrides an `agent_id` key in `metadata`).

`fail_open` applies **only** when the gateway cannot be reached or answers with a server error (timeout, network error, open circuit breaker, any gateway 5xx — including a 503 when the gateway could not record the trace):
- `True` — the content goes through **unchecked**: the result is `ALLOW` with `checked=False` and `reason="gateway_error: not checked, gateway not reachable (fail_open): ..."`.
- `False` — the result is `BLOCK`. Use for regulated entities; never trade compliance for uptime.

Every other error is `BLOCK` with `checked=False`, whatever `fail_open` says: a request the gateway rejects (invalid API key, bad request), an answer that is no verdict (see below) and any error before the request is sent (`reason="client_error: not checked, ..."`).

## GovernanceResult

```python
class GovernanceResult(BaseModel):
    decision: Literal["ALLOW", "BLOCK", "MODIFY", "ANONYMIZED", "REDACTED", "REQUIRE_APPROVAL", "FLAGGED"]
    trace_id: str
    modified_content: str | None   # for MODIFY, ANONYMIZED, REDACTED
    reason: str | None
    checked: bool                  # True only for a readable verdict of the gateway
    policy_violations: list[str] | None   # always None: not reported (see below)
    attestation_status: Literal["PENDING", "ANCHORED", "LOCAL_ONLY", "FAILED", "SKIPPED"] | None

    @property
    def allowed(self) -> bool: ...  # True for ALLOW and FLAGGED
    @property
    def masked(self) -> bool: ...   # True for MODIFY, ANONYMIZED, REDACTED
    @property
    def blocked(self) -> bool: ...  # True for BLOCK and REQUIRE_APPROVAL
```

Decision mapping from the gateway:

| Gateway value | Tool decision | Action |
|---------------|---------------|--------|
| `PASSED` (`ALLOWED`) | `ALLOW` | Proceed |
| `FLAGGED` | `FLAGGED` | Proceed, log |
| `MODIFIED` | `MODIFY` | Use `modified_content` |
| `ANONYMIZED` | `ANONYMIZED` | Personal data masked — use `modified_content` |
| `REDACTED` | `REDACTED` | Credential masked — use `modified_content` |
| `BLOCKED` | `BLOCK` | Stop |
| `PENDING_APPROVAL` | `REQUIRE_APPROVAL` | Pause, route to review |
| `RATE_LIMITED` | `BLOCK` | Stop, backoff (`checked=False`) |
| anything else | `BLOCK` | Fail-closed (`checked=False`) |

`checked` is `True` exactly when the gateway returned a readable verdict on this content: one of the values above except `RATE_LIMITED`, together with the trace the gateway records for every verdict (`trace_id`). Every other answer is `BLOCK` with `checked=False` and a `reason` that starts with `gateway_error: not checked:` and names the answer (`decision …, HTTP …`): the SDK's `ERROR` (an answer it cannot read, a decision value it does not know), a rate limit, an empty answer or an error body (its message, code and request id are kept in `reason`). `reason` is always text.

`ANONYMIZED` and `REDACTED` need `palveron-sdk` 1.2.0 or newer. With `palveron-sdk` 1.1.0 the SDK reports both as `ERROR`, so the tool returns `BLOCK` (no `modified_content`), as before.

`policy_violations` is always `None`: the verify answer the SDK reads names no policy IDs, and `None` means "not reported", never "no rule fired". Look the trace up in the Palveron dashboard by `trace_id`.

## Works with `palveron-google-adk`

`palveron-adk-tool` and [`palveron-google-adk`](https://pypi.org/project/palveron-google-adk/) are complementary:

| | `palveron-google-adk` | `palveron-adk-tool` |
|---|---|---|
| Mode | Automatic (callbacks) | Explicit (agent calls tool) |
| Wire-in | `before_/after_tool_callback`, `before_model_callback` | `tools=[governance_tool.as_tool(), ...]` |
| Trigger | Every model and tool call | Agent decides when |
| Use case | Govern everything by default | High-stakes drafts, A2A, social posting |

A single agent can use both — automatic governance as the floor, explicit governance for moments the model should be aware of (e.g. before producing a user-visible message).

## Compliance

Every check is recorded as a trace in your Palveron project, retrievable by `trace_id`, and is part of the audit trail your Palveron project keeps. See the [Palveron documentation](https://docs.palveron.com).

## Requirements

- Python 3.10+
- [`palveron-sdk`](https://pypi.org/project/palveron-sdk/) ≥ 1.1.0
- [`google-adk`](https://pypi.org/project/google-adk/) ≥ 0.1.0
- [`pydantic`](https://pypi.org/project/pydantic/) ≥ 2.0.0

## Links

- [Palveron documentation](https://docs.palveron.com)
- [`palveron-governance` Skill for flare-ai-skills](https://github.com/flare-foundation/flare-ai-skills/tree/main/skills/palveron-governance-skill)
- [Flare AI Kit](https://github.com/flare-foundation/flare-ai-kit)
- [Coston2 explorer](https://coston2.testnet.flarescan.com)
- [Source on GitHub](https://github.com/palveron/palveron-adk-tool)

## License

[MIT](./LICENSE)
