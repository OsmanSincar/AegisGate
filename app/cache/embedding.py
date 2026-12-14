import asyncio
from hashlib import file_digest
from math import isfinite
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.storage.config import EMBEDDING_DIMENSION, EMBEDDING_MODEL_ID

MODEL_COMMIT = "ccc66d3bcd826f577e26b9a4072cc5fe3a7ad6a3"
EMBEDDING_REVISION = f"{EMBEDDING_MODEL_ID}@{MODEL_COMMIT}"
DEFAULT_MODEL_DIR = Path("models/multilingual-e5-small")
_ARTIFACTS = {
    "model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}
_INPUT_NAMES = {"input_ids", "attention_mask", "token_type_ids"}
_OUTPUT_NAME = "last_hidden_state"


class EmbeddingUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("Local embedding unavailable")


class EmbeddingService:
    """Load once at startup and reuse the CPU session across requests."""

    revision = EMBEDDING_REVISION

    def __init__(
        self,
        tokenizer: Tokenizer,
        session: ort.InferenceSession,
        *,
        concurrency: int,
        timeout_s: float,
    ) -> None:
        self._tokenizer = tokenizer
        self._session = session
        self._inputs = {item.name for item in session.get_inputs()}
        output = next(
            (item for item in session.get_outputs() if item.name == _OUTPUT_NAME), None
        )
        if (
            not {"input_ids", "attention_mask"} <= self._inputs <= _INPUT_NAMES
            or output is None
            or len(output.shape) != 3
            or output.shape[-1] != EMBEDDING_DIMENSION
        ):
            raise EmbeddingUnavailable()
        self._slots = asyncio.Semaphore(concurrency)
        self._timeout_s = timeout_s

    @classmethod
    async def load(
        cls,
        model_dir: Path = DEFAULT_MODEL_DIR,
        *,
        concurrency: int = 1,
        timeout_s: float = 2,
    ) -> "EmbeddingService":
        if type(concurrency) is not int or concurrency < 1:
            raise ValueError("Embedding concurrency must be a positive integer")
        if not isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Embedding timeout must be finite and positive")

        def load_local() -> tuple[Tokenizer, ort.InferenceSession]:
            for filename, expected in _ARTIFACTS.items():
                with (model_dir / filename).open("rb") as asset:
                    if file_digest(asset, "sha256").hexdigest() != expected:
                        raise EmbeddingUnavailable()
            tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
            tokenizer.enable_truncation(max_length=512)
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            session = ort.InferenceSession(
                str(model_dir / "model.onnx"),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            return tokenizer, session

        try:
            tokenizer, session = await asyncio.to_thread(load_local)
            return cls(tokenizer, session, concurrency=concurrency, timeout_s=timeout_s)
        except Exception:
            raise EmbeddingUnavailable() from None

    async def embed(self, text: str) -> tuple[float, ...]:
        if not text.strip() or self._slots.locked():
            raise EmbeddingUnavailable()
        await self._slots.acquire()
        try:
            work = asyncio.get_running_loop().run_in_executor(None, self._embed, text)
        except RuntimeError:
            self._slots.release()
            raise EmbeddingUnavailable() from None
        # The worker retains its slot even if the request times out or is cancelled.
        work.add_done_callback(self._release_slot)
        try:
            async with asyncio.timeout(self._timeout_s):
                return await asyncio.shield(work)
        except Exception:
            raise EmbeddingUnavailable() from None

    def _release_slot(self, task: asyncio.Future[tuple[float, ...]]) -> None:
        self._slots.release()
        if not task.cancelled():
            task.exception()

    def _embed(self, text: str) -> tuple[float, ...]:
        # Both sides are FAQ queries. The E5 query prefix applies to both.
        encoded = self._tokenizer.encode("query: " + text)
        if encoded.overflowing or not encoded.ids:
            raise EmbeddingUnavailable()
        ids = np.asarray([encoded.ids], dtype=np.int64)
        mask = np.asarray([encoded.attention_mask], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            inputs["token_type_ids"] = np.asarray([encoded.type_ids], dtype=np.int64)

        hidden = self._session.run([_OUTPUT_NAME], inputs)[0]
        if hidden.shape != (1, ids.shape[1], EMBEDDING_DIMENSION) or not mask.any():
            raise EmbeddingUnavailable()
        pooled = np.mean(hidden[0, mask[0].astype(bool)], axis=0, dtype=np.float64)
        norm = np.linalg.norm(pooled)
        if not np.isfinite(norm) or norm <= 0:
            raise EmbeddingUnavailable()
        return tuple((pooled / norm).tolist())
