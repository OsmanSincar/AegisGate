import json
import os
import socket
import subprocess
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from storage.test_storage_integration import (
    isolated_storage_config as isolated_storage_config,
)

from app.api.settings import GatewaySettings
from app.cache.embedding import DEFAULT_MODEL_DIR
from app.cache.policy import canonical_request_hash
from app.main import create_app
from app.providers import MockProvider, MockStep, ProviderMessage, ProviderRequest
from app.storage import PostgresPool, StorageConfig, run_async
from scripts.provision_key import provision_key

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COMPOSE_FILE = _REPO_ROOT / "compose.yaml"
_SMOKE_OVERRIDE = Path(__file__).resolve().parent / "compose.smoke.override.yaml"
_MOCK_UPSTREAM_SCRIPT = Path(__file__).resolve().parent / "mock_upstream.py"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _pinned_model_dir() -> Path:
    configured = os.environ.get("AEGISGATE_TEST_MODEL_DIR")
    candidate = Path(configured) if configured else (_REPO_ROOT / DEFAULT_MODEL_DIR)
    if (
        not (candidate / "model.onnx").is_file()
        or not (candidate / "tokenizer.json").is_file()
    ):
        pytest.fail(
            "Pinned ONNX model assets are required for deployment smoke tests. "
            "Set AEGISGATE_TEST_MODEL_DIR or populate models/multilingual-e5-small."
        )
    return candidate.resolve()


def _run_compose(
    project: str,
    args: list[str],
    *,
    env: dict[str, str],
    include_override: bool = False,
    check: bool = True,
    redact: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    cmd = ["docker", "compose", "-p", project, "-f", str(_COMPOSE_FILE)]
    if include_override:
        cmd.extend(["-f", str(_SMOKE_OVERRIDE)])
    cmd.extend(["--profile", "app", *args])
    proc = subprocess.run(
        cmd,
        cwd=_REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=240,
        check=False,
    )
    if check and proc.returncode != 0:
        detail = f"{proc.stdout}\n{proc.stderr}".strip()
        for secret in redact:
            if secret:
                detail = detail.replace(secret, "<redacted>")
        raise RuntimeError(
            f"docker compose {args} failed with exit code {proc.returncode}:\n{detail}"
        )
    return proc


def test_compose_config_wires_runtime_inputs_and_readonly_model_mount() -> None:
    env = os.environ.copy()
    env.update(
        {
            "AEGISGATE_API_KEY_HMAC_SECRET": "fixture-hmac-secret-config-check",
            "AEGISGATE_GATEWAY_CONFIG": json.dumps(
                {
                    "gemini_models": {"chat": "gemini-2.5-fixture"},
                    "groq_models": {"chat": "groq-fixture"},
                }
            ),
            "GEMINI_API_KEY": "fixture-gemini-key-config-check",
            "GROQ_API_KEY": "fixture-groq-key-config-check",
            "AEGISGATE_MODEL_DIR": str(_pinned_model_dir()),
        }
    )
    proc = _run_compose(
        "aegisgate-config-check", ["config", "--format", "json"], env=env
    )
    rendered = json.loads(proc.stdout)
    gateway = rendered["services"]["gateway"]
    gw_env = gateway["environment"]

    assert gw_env["AEGISGATE_API_KEY_HMAC_SECRET"] == "fixture-hmac-secret-config-check"
    assert gw_env["GEMINI_API_KEY"] == "fixture-gemini-key-config-check"
    assert gw_env["GROQ_API_KEY"] == "fixture-groq-key-config-check"
    assert json.loads(gw_env["AEGISGATE_GATEWAY_CONFIG"]) == {
        "gemini_models": {"chat": "gemini-2.5-fixture"},
        "groq_models": {"chat": "groq-fixture"},
    }

    volumes = gateway.get("volumes", [])
    model_mounts = [
        v for v in volumes if v.get("target") == "/app/models/multilingual-e5-small"
    ]
    assert len(model_mounts) == 1
    assert model_mounts[0]["read_only"] is True

    hc_test = " ".join(gateway["healthcheck"]["test"])
    assert "/health/ready" in hc_test


def test_readiness_distinguishes_liveness_from_chat_readiness_and_missing_model(
    isolated_storage_config: StorageConfig,
    tmp_path: Path,
) -> None:
    async def run() -> None:
        # 1. Missing auth and providers -> live=200, ready=503 (not_ready)
        unconfigured = create_app(
            gateway_settings=GatewaySettings(model_dir=tmp_path / "missing"),
            storage_config=isolated_storage_config,
        )
        async with unconfigured.router.lifespan_context(unconfigured):
            async with AsyncClient(
                transport=ASGITransport(app=unconfigured), base_url="http://testserver"
            ) as client:
                live = await client.get("/health/live")
                ready = await client.get("/health/ready")
                assert live.status_code == 200
                assert live.json() == {"status": "ok"}
                assert ready.status_code == 503
                assert ready.json() == {
                    "status": "not_ready",
                    "dependencies": {"postgres": "ok", "redis": "ok"},
                }

        # 2. Auth + providers configured, model absent -> live=200, ready=200 (L2 gracefully off)
        configured = create_app(
            gateway_settings=GatewaySettings(
                hmac_secret="fixture-hmac-secret-for-readiness-test",  # type: ignore[arg-type]
                model_dir=tmp_path / "missing",
            ),
            storage_config=isolated_storage_config,
            providers=(
                MockProvider([MockStep(text="ok")], name="mock-primary"),
                MockProvider([MockStep(text="ok")], name="mock-fallback"),
            ),
        )
        async with configured.router.lifespan_context(configured):
            async with AsyncClient(
                transport=ASGITransport(app=configured), base_url="http://testserver"
            ) as client:
                live = await client.get("/health/live")
                ready = await client.get("/health/ready")
                assert live.status_code == 200
                assert ready.status_code == 200
                assert ready.json() == {
                    "status": "ready",
                    "dependencies": {"postgres": "ok", "redis": "ok"},
                }

    run_async(run())


def test_built_gateway_container_authenticated_chat_smoke() -> None:
    project = f"aegisgate-smoke-{uuid4().hex[:8]}"
    pg_port = _free_port()
    redis_port = _free_port()
    http_port = _free_port()
    model_dir = _pinned_model_dir()

    tenant_id = uuid4()
    fixture_hmac = f"fixture_hmac_{uuid4().hex}"
    fixture_gemini_key = f"fixture_gemini_{uuid4().hex}"
    fixture_groq_key = f"fixture_groq_{uuid4().hex}"

    smoke_prompt = "What is the container smoke check status?"
    smoke_fp = canonical_request_hash(
        ProviderRequest(
            model="chat",
            messages=(
                ProviderMessage("system", "Be concise."),
                ProviderMessage("user", smoke_prompt),
            ),
            temperature=0.0,
            max_tokens=32,
            request_id="fp",
        )
    )
    gateway_config = {
        "gemini_models": {"chat": "gemini-2.5-fixture"},
        "groq_models": {"chat": "groq-fixture"},
        "tenant_models": {str(tenant_id): ["chat"]},
        "exact_allowlist": {str(tenant_id): [smoke_fp]},
        "pricing": {
            "version": "smoke-2026-12",
            "source": "https://pricing.example.invalid/smoke",
            "effective_date": "2026-12-15",
            "prices": [
                {
                    "provider": "gemini",
                    "model": "gemini-2.5-fixture",
                    "input_per_million_usd": "1.00",
                    "output_per_million_usd": "2.00",
                    "source": "https://pricing.example.invalid/smoke",
                    "effective_date": "2026-12-15",
                }
            ],
        },
    }

    env = os.environ.copy()
    env.update(
        {
            "AEGISGATE_POSTGRES_PORT": str(pg_port),
            "AEGISGATE_REDIS_PORT": str(redis_port),
            "AEGISGATE_HTTP_PORT": str(http_port),
            "AEGISGATE_MODEL_DIR": str(model_dir),
            "AEGISGATE_API_KEY_HMAC_SECRET": fixture_hmac,
            "AEGISGATE_GATEWAY_CONFIG": json.dumps(gateway_config),
            "GEMINI_API_KEY": fixture_gemini_key,
            "GROQ_API_KEY": fixture_groq_key,
            "AEGISGATE_GEMINI_BASE_URL": "http://mock-upstream:9090/v1beta/models",
            "AEGISGATE_GROQ_BASE_URL": "http://mock-upstream:9090/openai/v1/chat/completions",
            "AEGISGATE_SMOKE_UPSTREAM_SCRIPT": str(_MOCK_UPSTREAM_SCRIPT.resolve()),
        }
    )
    secrets_to_redact = (fixture_hmac, fixture_gemini_key, fixture_groq_key)

    try:
        _run_compose(
            project,
            ["up", "-d", "--build", "--wait"],
            env=env,
            include_override=True,
            redact=secrets_to_redact,
        )

        # Verify built image contains neither fixture secrets nor ONNX model files.
        image_name = f"{project}-gateway"
        history = subprocess.run(
            ["docker", "image", "history", "--no-trunc", image_name],
            text=True,
            capture_output=True,
            timeout=30,
            check=True,
        ).stdout
        for secret in (fixture_hmac, fixture_gemini_key, fixture_groq_key):
            assert secret not in history
        assert "model.onnx" not in history

        image_models = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--entrypoint",
                "sh",
                image_name,
                "-c",
                "ls -A /app/models",
            ],
            text=True,
            capture_output=True,
            timeout=30,
            check=True,
        ).stdout.strip()
        assert image_models == ""

        # Verify pinned ONNX model is mounted read-only inside the running gateway container.
        model_check = _run_compose(
            project,
            [
                "exec",
                "-T",
                "gateway",
                "sh",
                "-c",
                "test -r /app/models/multilingual-e5-small/model.onnx && "
                "test -r /app/models/multilingual-e5-small/tokenizer.json && "
                "! touch /app/models/multilingual-e5-small/.write_probe 2>/dev/null",
            ],
            env=env,
            include_override=True,
        )
        assert model_check.returncode == 0

        # Provision a fixture tenant and API key in the isolated PostgreSQL instance.
        dsn = (
            f"postgresql://aegisgate:aegisgate_local_dev@127.0.0.1:{pg_port}/aegisgate"
        )

        async def _seed_key() -> str:
            pool = PostgresPool(StorageConfig(database_dsn=dsn))
            await pool.open()
            try:
                async with pool.pool.connection() as conn:
                    await conn.execute(
                        "INSERT INTO tenants (id, name) VALUES (%s, %s)",
                        (tenant_id, "compose-smoke-tenant"),
                    )
                return await provision_key(
                    pool, tenant_id=tenant_id, hmac_secret=fixture_hmac.encode()
                )
            finally:
                await pool.close()

        api_key = run_async(_seed_key())
        base_url = f"http://127.0.0.1:{http_port}"

        with httpx.Client(base_url=base_url, timeout=15.0) as client:
            live = client.get("/health/live")
            assert live.status_code == 200
            assert live.json() == {"status": "ok"}

            ready = client.get("/health/ready")
            assert ready.status_code == 200
            assert ready.json() == {
                "status": "ready",
                "dependencies": {"postgres": "ok", "redis": "ok"},
            }

            # Invalid API key is rejected before provider dispatch.
            unauth = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer ag_invalid_smoke_key"},
                json={
                    "model": "chat",
                    "messages": [{"role": "user", "content": smoke_prompt}],
                    "temperature": 0.0,
                    "max_tokens": 32,
                    "stream": False,
                },
            )
            assert unauth.status_code == 401

            # Interleaved system message is rejected with 422 before upstream dispatch.
            interleaved = client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": "chat",
                    "messages": [
                        {"role": "user", "content": "Hello"},
                        {"role": "system", "content": "Late instruction"},
                    ],
                    "temperature": 0.0,
                    "max_tokens": 32,
                    "stream": False,
                },
            )
            assert interleaved.status_code == 422

            # Authenticated chat succeeds against isolated mock upstream.
            chat_body = {
                "model": "chat",
                "messages": [
                    {"role": "system", "content": "Be concise."},
                    {"role": "user", "content": smoke_prompt},
                ],
                "temperature": 0.0,
                "max_tokens": 32,
                "stream": False,
            }
            first = client.post(
                "/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "X-Cache-Mode": "exact",
                },
                json=chat_body,
            )
            assert first.status_code == 200
            assert first.headers["X-Provider"] == "gemini"
            assert first.headers["X-Cache"] == "MISS"
            first_json = first.json()
            assert (
                first_json["choices"][0]["message"]["content"]
                == "deterministic-container-smoke-reply"
            )
            # Public usage preserves V1 shape while pricing includes 20 thinking tokens.
            assert first_json["usage"] == {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 35,
            }

            second = client.post(
                "/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "X-Cache-Mode": "exact",
                },
                json=chat_body,
            )
            assert second.status_code == 200
            assert second.headers["X-Cache"] == "HIT-L1"

            # Verify metrics recorded thinking-inclusive cost ($0.00006000) and unbilled HIT-L1.
            time.sleep(0.05)
            metrics = client.get(
                "/metrics", headers={"Authorization": f"Bearer {api_key}"}
            )
            assert metrics.status_code == 200
            summary = metrics.json()
            assert summary["total_requests"] == 2
            assert summary["cache_outcomes"]["MISS"] == 1
            assert summary["cache_outcomes"]["HIT-L1"] == 1
            assert Decimal(str(summary["estimated_cost_usd"])) == Decimal("0.00006000")

        # Verify container logs do not leak any fixture secrets.
        logs = _run_compose(
            project, ["logs", "gateway"], env=env, include_override=True
        ).stdout
        for secret in (fixture_hmac, fixture_gemini_key, fixture_groq_key, api_key):
            assert secret not in logs
    finally:
        _run_compose(
            project,
            ["down", "-v", "--remove-orphans", "--rmi", "local"],
            env=env,
            include_override=True,
            check=False,
        )
