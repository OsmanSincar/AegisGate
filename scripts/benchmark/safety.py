from collections.abc import Mapping
from os import environ
from urllib.parse import urlparse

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


class LiveEndpointBlockedError(RuntimeError):
    """Raised when benchmark startup detects a non-local target or live provider config."""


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


def validate_benchmark_safety(
    *,
    target_host: str,
    provider_mode: str = "mock",
    env: Mapping[str, str] | None = None,
) -> str:
    """Run all fail-closed benchmark startup checks and return normalized local URL."""
    validate_no_live_providers(provider_mode=provider_mode, env=env)
    return validate_local_target_host(target_host)
