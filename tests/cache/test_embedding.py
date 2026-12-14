import asyncio
import math
import os
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from app.cache.embedding import (
    DEFAULT_MODEL_DIR,
    EMBEDDING_REVISION,
    EmbeddingService,
    EmbeddingUnavailable,
)


@pytest.fixture(scope="session")
def embedding_service() -> EmbeddingService:
    model_dir = Path(os.environ.get("AEGISGATE_TEST_MODEL_DIR", str(DEFAULT_MODEL_DIR)))
    if not all(
        (model_dir / name).is_file() for name in ("model.onnx", "tokenizer.json")
    ):
        pytest.fail("Install the pinned local artifacts using tasks/TASK-008.md")
    return asyncio.run(EmbeddingService.load(model_dir))


def test_real_cpu_onnx_output_is_normalized(
    embedding_service: EmbeddingService,
) -> None:
    async def run() -> None:
        first = await embedding_service.embed("Mağaza saat kaçta açılıyor?")
        second = await embedding_service.embed("Mağaza saat kaçta açılıyor?")
        assert len(first) == 384
        assert all(math.isfinite(value) for value in first)
        assert math.hypot(*first) == pytest.approx(1, abs=1e-7)
        assert first == pytest.approx(second, abs=1e-7)
        assert embedding_service.revision == EMBEDDING_REVISION
        assert embedding_service._session.get_providers() == ["CPUExecutionProvider"]

    asyncio.run(run())


def test_loader_rejects_unverified_artifacts(tmp_path: Path) -> None:
    (tmp_path / "model.onnx").write_bytes(b"not the pinned model")
    with pytest.raises(EmbeddingUnavailable):
        asyncio.run(EmbeddingService.load(tmp_path))


@pytest.mark.parametrize("cancel", [True, False], ids=["cancel", "timeout"])
def test_inference_keeps_its_slot_until_worker_finishes(
    embedding_service: EmbeddingService, cancel: bool
) -> None:
    async def run() -> None:
        model = EmbeddingService(
            embedding_service._tokenizer,
            embedding_service._session,
            concurrency=1,
            timeout_s=2 if cancel else 0.1,
        )
        started = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()
        vector = (1.0,) + (0.0,) * 383

        def blocked(text: str) -> tuple[float, ...]:
            loop.call_soon_threadsafe(started.set)
            release.wait(3)
            return vector

        with patch.object(model, "_embed", side_effect=blocked):
            try:
                request = asyncio.create_task(model.embed("approved FAQ"))
                await asyncio.wait_for(started.wait(), 2)
                if cancel:
                    request.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await request
                else:
                    with pytest.raises(EmbeddingUnavailable):
                        await request
                with pytest.raises(EmbeddingUnavailable):
                    await model.embed("another approved FAQ")
            finally:
                release.set()

        async with asyncio.timeout(3):
            while model._slots.locked():
                await asyncio.sleep(0.01)
        with patch.object(model, "_embed", return_value=vector):
            assert await model.embed("now available") == vector

    asyncio.run(run())
