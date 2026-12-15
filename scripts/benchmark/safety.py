import hashlib
import hmac
import json
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from os import environ
from typing import Literal, Protocol, runtime_checkable
from urllib.error import URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from app.providers.mock import MockProvider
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
_TRUSTED_HARNESS_TYPES = frozenset(
    {
        ("scripts.benchmark.local_mock_server", "LocalMockGatewayServer"),
        ("scripts.benchmark.integrated_gateway", "IntegratedMockGatewayServer"),
    }
)

ATTESTATION_PATH = "/__aegis_benchmark_attest__"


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
    def provider_mode(self) -> str: ...

    @property
    def dispatch_tracker(self) -> DispatchTracker: ...

    @property
    def providers(self) -> tuple[CountingMockProvider, CountingMockProvider]: ...

    @property
    def harness_token(self) -> str: ...

    @property
    def is_running(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class HarnessSession:
    """Registry-owned proof of an active, isolated mock benchmark server."""

    session_id: str
    session_secret: str
    target: object
    url: str
    target_type: Literal["local_mock_harness", "integrated_mock_gateway"]
    provider_mode: str
    dispatch_tracker: DispatchTracker
    providers: tuple[CountingMockProvider, CountingMockProvider]


_REGISTRY_LOCK = threading.Lock()
_ACTIVE_HARNESS_SESSIONS: dict[str, HarnessSession] = {}


def compute_attestation_mac(
    *,
    session_secret: str,
    session_id: str,
    nonce: str,
    target_type: str,
    provider_mode: str,
    target_url: str,
) -> str:
    message = json.dumps(
        [session_id, nonce, target_type, provider_mode, target_url],
        separators=(",", ":"),
    ).encode("ascii")
    return hmac.new(session_secret.encode("ascii"), message, hashlib.sha256).hexdigest()


def target_attestation(session: HarnessSession, nonce: str) -> dict[str, object]:
    """Sign the server-owned listener URL. Request headers cannot select the URL."""
    return {
        "session_id": session.session_id,
        "target_type": session.target_type,
        "provider_mode": session.provider_mode,
        "target_url": session.url,
        "mock_only": True,
        "mac": compute_attestation_mac(
            session_secret=session.session_secret,
            session_id=session.session_id,
            nonce=nonce,
            target_type=session.target_type,
            provider_mode=session.provider_mode,
            target_url=session.url,
        ),
    }


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_providers(
    providers: tuple[CountingMockProvider, CountingMockProvider],
    tracker: DispatchTracker,
) -> None:
    if len(providers) != 2 or not all(
        isinstance(p, CountingMockProvider)
        and isinstance(p.inner, MockProvider)
        and p.tracker is tracker
        for p in providers
    ):
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target providers are not verified CountingMockProvider(MockProvider) instances bound to the harness tracker"
        )


def register_harness_session(
    target: object,
    *,
    url: str,
    target_type: Literal["local_mock_harness", "integrated_mock_gateway"],
    provider_mode: str,
    dispatch_tracker: DispatchTracker,
    providers: tuple[CountingMockProvider, CountingMockProvider],
) -> HarnessSession:
    """Register a concrete harness-owned mock server in the process-local active session table."""
    target_cls = type(target)
    if (target_cls.__module__, target_cls.__name__) not in _TRUSTED_HARNESS_TYPES:
        raise LiveEndpointBlockedError(
            "Refusing to register untrusted benchmark target class"
        )
    normalized_url = validate_local_target_host(url)
    normalized_mode = provider_mode.strip().lower()
    if normalized_mode not in _ALLOWED_PROVIDER_MODES:
        raise LiveEndpointBlockedError(
            f"Refusing unsupported benchmark provider_mode: {provider_mode!r}"
        )
    if target_type not in _ALLOWED_TARGET_TYPES:
        raise LiveEndpointBlockedError(
            f"Refusing unsupported benchmark target_type: {target_type!r}"
        )
    if not isinstance(dispatch_tracker, DispatchTracker):
        raise LiveEndpointBlockedError(
            "Refusing benchmark registration without a DispatchTracker"
        )
    _validate_providers(providers, dispatch_tracker)

    session = HarnessSession(
        session_id=secrets.token_hex(16),
        session_secret=secrets.token_hex(32),
        target=target,
        url=normalized_url,
        target_type=target_type,
        provider_mode=normalized_mode,
        dispatch_tracker=dispatch_tracker,
        providers=providers,
    )
    with _REGISTRY_LOCK:
        _ACTIVE_HARNESS_SESSIONS[session.session_id] = session
    return session


def unregister_harness_session(session_id: str | None) -> None:
    if not session_id:
        return
    with _REGISTRY_LOCK:
        _ACTIVE_HARNESS_SESSIONS.pop(session_id, None)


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
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.params:
        raise LiveEndpointBlockedError(
            "Benchmark target_host must be a loopback origin"
        )
    try:
        port = parsed.port
    except ValueError:
        raise LiveEndpointBlockedError("Invalid benchmark target port") from None
    if port == 0:
        raise LiveEndpointBlockedError("Invalid benchmark target port")
    authority = f"[{hostname}]" if ":" in hostname else hostname
    return f"http://{authority}:{80 if port is None else port}"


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


def verify_target_attestation(
    *,
    target_host: str,
    session_id: str,
    session_secret: str,
    expected_target_type: str,
    expected_provider_mode: str,
    timeout_s: float = 3.0,
) -> str:
    """Perform a cryptographic challenge-response GET handshake before any POST load."""
    normalized_host = validate_local_target_host(target_host)
    if (
        not session_id
        or len(session_id) < 32
        or not session_secret
        or len(session_secret) < 64
    ):
        raise LiveEndpointBlockedError(
            "Refusing benchmark traffic: missing or invalid harness session credentials"
        )
    nonce = secrets.token_hex(16)
    query = urlencode({"nonce": nonce})
    attest_url = f"{normalized_host}{ATTESTATION_PATH}?{query}"
    req = Request(attest_url, method="GET")
    try:
        # Keep verification on the same direct origin as the workload.
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(req, timeout=timeout_s) as resp:
            if int(resp.status) != 200:
                raise LiveEndpointBlockedError(
                    f"Target failed harness attestation with HTTP {resp.status}"
                )
            raw = resp.read().decode("utf-8")
    except LiveEndpointBlockedError:
        raise
    except (URLError, OSError, TimeoutError, ValueError) as exc:
        raise LiveEndpointBlockedError(
            "Target failed harness attestation: refusing to send benchmark traffic to unverified server"
        ) from exc

    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise LiveEndpointBlockedError(
            "Target returned non-JSON attestation response"
        ) from exc

    if not isinstance(payload, dict) or payload.get("mock_only") is not True:
        raise LiveEndpointBlockedError("Target did not attest mock_only=true")
    if payload.get("session_id") != session_id:
        raise LiveEndpointBlockedError(
            "Target attestation session_id mismatch (stale or foreign server)"
        )
    if payload.get("target_type") != expected_target_type:
        raise LiveEndpointBlockedError("Target attestation target_type mismatch")
    if payload.get("provider_mode") != expected_provider_mode:
        raise LiveEndpointBlockedError("Target attestation provider_mode mismatch")
    if payload.get("target_url") != normalized_host:
        raise LiveEndpointBlockedError("Target attestation listener URL mismatch")
    actual_mac = payload.get("mac")
    expected_mac = compute_attestation_mac(
        session_secret=session_secret,
        session_id=session_id,
        nonce=nonce,
        target_type=expected_target_type,
        provider_mode=expected_provider_mode,
        target_url=normalized_host,
    )
    if not isinstance(actual_mac, str) or not hmac.compare_digest(
        actual_mac, expected_mac
    ):
        raise LiveEndpointBlockedError(
            "Target failed cryptographic harness attestation MAC check"
        )
    return normalized_host


def verify_harness_target(
    target: object,
    *,
    expected_host: str | None = None,
    expected_target_type: str | None = None,
    expected_provider_mode: str | None = None,
) -> HarnessSession:
    """Verify target is an active, registered, concrete harness server via registry + HMAC attestation.

    A duck-typed fake object, loopback URL, clean caller environment, or response header
    can never authorize benchmark traffic.
    """
    if target is None:
        raise LiveEndpointBlockedError(
            "Refusing unverified or arbitrary URL target: benchmark load requires a harness-owned mock target"
        )
    target_cls = type(target)
    if (target_cls.__module__, target_cls.__name__) not in _TRUSTED_HARNESS_TYPES:
        raise LiveEndpointBlockedError(
            "Refusing forged or untrusted benchmark target object"
        )

    session_id = getattr(target, "harness_token", None)
    if not isinstance(session_id, str) or not session_id:
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target has no active harness session"
        )

    with _REGISTRY_LOCK:
        session = _ACTIVE_HARNESS_SESSIONS.get(session_id)

    if session is None or session.target is not target:
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target session is inactive, stale, or forged"
        )
    if not getattr(target, "is_running", False):
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: harness-owned mock target is not running"
        )
    normalized_target_url = validate_local_target_host(getattr(target, "url", ""))
    if normalized_target_url != session.url:
        raise LiveEndpointBlockedError(
            "Refusing benchmark startup: target URL drifted from registered harness session"
        )
    if expected_host is not None:
        normalized_expected = validate_local_target_host(expected_host)
        if session.url != normalized_expected:
            raise LiveEndpointBlockedError(
                "Refusing benchmark startup: config target_host does not match harness-owned target URL"
            )
    if expected_target_type is not None and session.target_type != expected_target_type:
        raise LiveEndpointBlockedError(
            f"Refusing mismatched target_type: expected {expected_target_type!r}, got {session.target_type!r}"
        )
    if (
        expected_provider_mode is not None
        and session.provider_mode != expected_provider_mode.strip().lower()
    ):
        raise LiveEndpointBlockedError(
            f"Refusing mismatched provider_mode: expected {expected_provider_mode!r}, got {session.provider_mode!r}"
        )
    _validate_providers(session.providers, session.dispatch_tracker)

    verify_target_attestation(
        target_host=session.url,
        session_id=session.session_id,
        session_secret=session.session_secret,
        expected_target_type=session.target_type,
        expected_provider_mode=session.provider_mode,
    )
    return session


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
        verify_harness_target(
            target,
            expected_host=normalized_host,
            expected_provider_mode=provider_mode,
        )
    return normalized_host
