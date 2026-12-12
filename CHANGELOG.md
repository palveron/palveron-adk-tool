# Changelog

All notable changes to `palveron-adk-tool` are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.0] — 2026-12-12

### Fixed
- A call with `agent_id` never reached the gateway: the tool passed
  `agent_external_id`, a field the SDK's `VerifyRequest` does not have, the
  resulting `TypeError` was caught, and with `fail_open=True` (the default)
  the result was `ALLOW` with an empty `trace_id`. `agent_id` is now sent as
  `metadata["agent_id"]`, which every `palveron-sdk` version passes through
  and the gateway uses to assign the trace to the agent of your project.
- `fail_open` covers only an unreachable gateway (timeout, network error,
  open circuit breaker, gateway 5xx). A request the gateway rejects and any
  error before the request is sent are always `BLOCK`.
- `attestation_status` was always `PENDING` and `policy_violations` always
  `[]`, values the SDK never delivered. `attestation_status` now carries the
  gateway's `flare_status` (`PENDING`, `ANCHORED`, `LOCAL_ONLY`, `FAILED`,
  `SKIPPED`) or `None`; `policy_violations` is `None` ("not reported").

### Added
- `GovernanceResult.checked` — `False` whenever no verdict was obtained
  (unreachable gateway, rejected request, rate limit, error before sending);
  a fail-open `ALLOW` is visibly unchecked. The reason keeps the
  `gateway_error:` prefix (`client_error:` for an error before sending).
- Decisions `ANONYMIZED` and `REDACTED` (Palveron's built-in protection masked
  personal data or a credential), with the masked text in `modified_content`,
  and the property `GovernanceResult.masked`. They need `palveron-sdk` 1.2.0
  or newer; with 1.1.0 the SDK reports them as `ERROR` and the tool returns
  `BLOCK`, as before. The minimum stays `palveron-sdk>=1.1.0`.
- `tests/test_sdk_integration.py` runs the tool with the installed SDK and a
  replaced HTTP transport.

### Changed
- `AttestationStatus` no longer has `DISABLED` (the gateway has no such
  state; `LOCAL_ONLY` means "not anchored"). `policy_violations` and
  `attestation_status` are optional.
- README, examples and docstrings describe only what Palveron does: the
  built-in protection masks personal data and credentials; any other
  restriction is a rule you create in your Palveron project. Removed claims
  of checks, limits and texts Palveron does not ship, and of a fixed
  anchoring time.

## [1.1.0] — 2026-05-19

### Added
- Initial release of `palveron-adk-tool` — Palveron AI governance exposed as a Google ADK `FunctionTool`.
- `PalveronGovernanceTool` with synchronous `verify(content, metadata=...)` and `as_tool(name=...)` ADK adapter.
- `GovernanceConfig` (api_key, base_url, fail_open, timeout, agent_id, metadata) — frozen Pydantic model.
- `GovernanceResult` with action-oriented decisions (`ALLOW`, `BLOCK`, `MODIFY`, `REQUIRE_APPROVAL`, `FLAGGED`),
  `trace_id`, `modified_content`, `reason`, `policy_violations`, and `attestation_status`
  (`PENDING` / `ANCHORED` / `DISABLED`).
- Decision translation from raw gateway values (`ALLOWED`, `MODIFIED`, `BLOCKED`, `PENDING_APPROVAL`,
  `RATE_LIMITED`) to the action set; unknown values fail-closed to `BLOCK`.
- Fail-open / fail-closed behaviour on gateway errors, configurable per agent.
- Flare-specific example agents:
  - `examples/governed_flare_agent.py` — FTSO price + governance showcase.
  - `examples/defi_trading_agent.py` — SparkDEX swap drafts with three governance hops
    (pre-quote, pre-trade, post-trade receipt).
  - `examples/social_agent.py` — X / Telegram posting with a check between draft and post
    (wording corrected in 1.2.0).
- Unit tests (`tests/test_tool.py`, `tests/test_models.py`) with a stand-in Palveron client; no HTTP performed.
- PEP 561 `py.typed` marker.
- GitHub Actions workflows: `ci.yml` (Python 3.10–3.13 matrix build + test + import-check)
  and `publish.yml` (trusted-publisher PyPI release on tag).
