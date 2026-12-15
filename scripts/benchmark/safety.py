from collections.abc import Mapping
from os import environ
from typing import Literal, Protocol, runtime_checkable
from urllib.parse import urlparse

from scripts.benchmark.instrumentation import CountingMockProvider, DispatchTracker

_ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_FORBIDDEN_LIVE_ENV_KEYS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "AEGISGATE_GEMINI_API_KEY",
    "AEGISGATE_GROQ_API_KEY",
)

_FORBIDDEN_LIVE_FLAGS = (
    "AEGISGATE_RUN_LIVE_TESTS",
    "AEGISGATE_LIVE_PROVIDERS",
)

_ALLOWED_PROVIDER_MODES = frozenset({"mock", "chaos"})
_ALLOWED_TARGET_TYPES = frozenset({"local_mock_harness", "integrated_mock_gateway"})


class LiveEndpointBlockedError(RuntimeError):
    """Raised when benchmark startup detects a non-local, unverified, or live-configured target."""


@runtime_checkable
class HarnessTargetProtocol(Protocol):
    """Contract for an isolated, harness-owned mock target authorized to receive load."""

    @property
    def url(self) -> str: ...

    @property
    def target_type(
        self,
    ) -> Literal["local_mock_harness", "integrated_mock_gateway"]: ...

    @property
    def dispatch_tracker(self) -> DispatchTracker: ...

    @property
    def providers(self) -> tuple[CountingMockProvider, CountingMockProvider]: ...

    @property
    def harness_token(self) -> str: ...

    @property
    def is_running(self) -> bool: ...


def validate_local_target_host(target_host: str) -> str:
    """Allow only loopback HTTP targets; fail closed for any external or live endpoint."""
    cleaned = target_host.strip()
    if not cleaned:
        raise LiveEndpointBlockedError("Benchmark target_host must not be empty")
    parsed = urlparse(cleaned)
    if parsed.scheme != "http":
        raise LiveEndpointBlockedError(
            "Benchmark target_host must use plain local http:// scheme"
        )
    hostname = (parsed.hostname or "").lower()
    if hostname not in _ALLOWED_LOCAL_HOSTS:
        raise LiveEndpointBlockedError(
            f"Refusing non-local benchmark target host: {hostname or '<missing>'}"
        )
    if parsed.username or parsed.password:
        raise LiveEndpointBlockedError(
            "Benchmark target_host must not embed credentials"
        )
    return cleaned.rstrip("/")


def validate_no_live_providers(
    *,
    provider_mode: str,
    env: Mapping[str, str] | None = None,
) -> None:
    """Fail closed if live providers or live API keys are configured."""
    normalized_mode = provider_mode.strip().lower()
    if normalized_mode not in _ALLOWED_PROVIDER_MODES:
        raise LiveEndpointBlockedError(
            f"Benchmark provider_mode must be one of {sorted(_ALLOWED_PROVIDER_MODES)}, got {provider_mode!r}"
        )

    effective_env = environ if env is None else env
    configured_mode = effective_env.get("AEGISGATE_PROVIDER_MODE", "").strip().lower()
    if configured_mode and configured_mode not in _ALLOWED_PROVIDER_MODES:
        raise LiveEndpointBlockedError(
            f"Refusing benchmark startup with AEGISGATE_PROVIDER_MODE={configured_mode!r}"
        )

    for key in _FORBIDDEN_LIVE_ENV_KEYS:
        if effective_env.get(key, "").strip():
            raise LiveEndpointBlockedError(
                f"Refusing benchmark startup while live provider key {key} is configured"
            )

    for flag in _FORBIDDEN_LIVE_FLAGS:
        val = effective_env.get(flag, "").strip().lower()
        if val in {"1", "true", "yes", "on"}:
            raise LiveEndpointBlockedError(
                f"Refusing benchmark startup while {flag} is enabled"
            )


def verify_harness_target(
    target: object,
    *,
    expected_host: str | None = None,
    expected_target_type: str | None = None,
) -> HarnessTargetProtocol:
    """Verify the target is a live, harness-owned mock instance before any traffic is sent.

    A loopback URL, clean caller environment, or self-reported response header alone
    can never authorize benchmark traffic.
    """
    if target is None or not isinstance(target, HarnessTargetProtocol):
        raise LiveEndpointBlockedError(
            "Refusing unverified or arbitrary URL target: benchmark load requires a harness-owned mock target"
        )
    if not target.is_running:
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: harness-owned mock target is not running"
        )
    normalized_target_url = validate_local_target_host(target.url)
    if expected_host is not None:
        normalized_expected = validate_local_target_host(expected_host)
        if normalized_target_url != normalized_expected:
            raise LiveEndpointBlockedError(
                "Refusing benchmark startup: config target_host does not match harness-owned target URL"
            )
    if target.target_type not in _ALLOWED_TARGET_TYPES:
        raise LiveEndpointBlockedError(
            f"Refusing unsupported benchmark target_type: {target.target_type!r}"
        )
    if expected_target_type is not None and target.target_type != expected_target_type:
        raise LiveEndpointBlockedError(
            f"Refusing mismatched target_type: expected {expected_target_type!r}, got {target.target_type!r}"
        )
    if not isinstance(target.dispatch_tracker, DispatchTracker):
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target lacks a verified DispatchTracker"
        )
    if not target.harness_token or len(target.harness_token) < 32:
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target lacks a valid harness ownership token"
        )
    providers = target.providers
    if len(providers) != 2 or not all(
        isinstance(p, CountingMockProvider) and p.tracker is target.dispatch_tracker
        for p in providers
    ):
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target providers are not verified CountingMockProvider instances bound to the harness tracker"
        )
    return target


def validate_benchmark_safety(
    *,
    target_host: str,
    provider_mode: str = "mock",
    env: Mapping[str, str] | None = None,
    target: object = None,
    require_harness_target: bool = True,
) -> str:
    """Run all fail-closed benchmark startup checks and return normalized local URL."""
    validate_no_live_providers(provider_mode=provider_mode, env=env)
    normalized_host = validate_local_target_host(target_host)
    if require_harness_target:
        verify_harness_target(target, expected_host=normalized_host)
    return normalized_host
