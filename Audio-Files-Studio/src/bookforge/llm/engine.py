"""Singleton wrapper around a local llama.cpp model, isolated in a subprocess.

Running llama.cpp and PyTorch (F5-TTS / XTTS / StyleTTS2) in the same process
crashes with ``torch can only be initialized once per process`` because both
libraries initialise their own CUDA context. To avoid the conflict, every
inference is executed in a freshly spawned subprocess that only imports
llama.cpp (never torch), so each side owns its own CUDA context.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import queue
from pathlib import Path
from typing import Any

logger = logging.getLogger("bookforge.llm.engine")

# HuggingFace repo + file for the instruction-tuned model.
# Q4_K_M quantisation, ~2GB on disk, fits comfortably on a 12GB GPU
# alongside XTTS v2 (which uses ~2-3GB when loaded).
MODEL_REPO = "bartowski/Qwen2.5-3B-Instruct-GGUF"
MODEL_FILE = "Qwen2.5-3B-Instruct-Q4_K_M.gguf"

# Hard cap on how long a single inference may take in the child process.
_INFERENCE_TIMEOUT = 300.0


# Where the model is cached. In the container, /models is a persistent volume.
def _resolve_cache_dir() -> Path:
    """Choose the fastest available model storage location.

    Priority:
      1. /llm-models       — WSL2 native named volume (fast)
      2. /models/llm       — Windows bind mount fallback (slow)
      3. ~/.cache/...      — Local dev fallback
    """
    if Path("/llm-models").exists():
        return Path("/llm-models")
    if Path("/models").exists():
        return Path("/models/llm")
    return Path.home() / ".cache" / "bookforge" / "llm"


MODEL_CACHE_DIR = _resolve_cache_dir()


def _generate_in_subprocess(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int,
    temperature: float,
    response_format: dict | None,
    repo_id: str,
    filename: str,
    n_gpu_layers: int,
    n_ctx: int,
    result_queue: Any,
) -> None:
    """Load the model and run a single inference, pushing the result to ``result_queue``.

    This function is the ``multiprocessing.Process`` target. It lives in this
    module on purpose: importing ``bookforge.llm.engine`` does not import
    torch, so a ``spawn``ed child never touches PyTorch.
    """
    try:
        from llama_cpp import Llama

        cache_dir = _resolve_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        local_path = cache_dir / filename

        if local_path.exists():
            logger.info(f"Loading LLM from local file: {local_path}")
            llm = Llama(
                model_path=str(local_path),
                n_gpu_layers=n_gpu_layers,
                n_ctx=n_ctx,
                verbose=False,
            )
        else:
            logger.info(
                f"Local model not found at {local_path}; "
                f"attempting HuggingFace download: {repo_id}/{filename}"
            )
            llm = Llama.from_pretrained(
                repo_id=repo_id,
                filename=filename,
                n_gpu_layers=n_gpu_layers,
                n_ctx=n_ctx,
                verbose=False,
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        kwargs: dict[str, Any] = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format

        response = llm.create_chat_completion(**kwargs)
        content = response["choices"][0]["message"]["content"]
        result_queue.put(("ok", content))
    except Exception as e:  # noqa: BLE001 - must surface the error to the parent
        logger.exception("LLM subprocess inference failed")
        result_queue.put(("error", f"{type(e).__name__}: {e}"))


def _terminate_process(process: mp.Process, result_queue: Any) -> None:
    """Ensure the child process and its queue are cleaned up."""
    try:
        if process.is_alive():
            process.terminate()
        process.join(timeout=10)
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
    finally:
        process.close()
        try:
            result_queue.close()
            result_queue.join_thread()
        except Exception:  # noqa: BLE001 - queue cleanup is best-effort
            pass


class LLMEngine:
    """Runs a llama.cpp model in an isolated subprocess.

    Not thread-safe for concurrent inference — callers should serialize.
    Each :meth:`generate` call spawns a fresh child process so the model
    (and its CUDA context) is torn down after every inference, keeping the
    parent process free for the TTS backends.
    """

    def __init__(
        self,
        repo_id: str = MODEL_REPO,
        filename: str = MODEL_FILE,
        n_gpu_layers: int = -1,
        n_ctx: int = 8192,
    ) -> None:
        self._repo_id = repo_id
        self._filename = filename
        self._n_gpu_layers = n_gpu_layers
        self._n_ctx = n_ctx

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        response_format: dict | None = None,
    ) -> str:
        """Run one inference in a subprocess and return the model's text.

        When ``response_format`` is ``{"type": "json_object"}``, llama-cpp-python
        constrains generation to produce valid JSON.

        Raises ``TimeoutError`` if the child does not respond within
        ``_INFERENCE_TIMEOUT`` seconds, and ``RuntimeError`` if the child
        reports an inference error.
        """
        # "num_workers=0 (or equivalent)": spawn (not fork) so the child is a
        # fresh process that imports only llama.cpp, never re-using the parent's
        # torch/CUDA state. On Windows spawn is the default; forcing it here
        # also covers Linux where fork would inherit torch.
        #
        # A malformed PYTHONHASHSEED in the inherited environment makes every
        # spawned child crash at interpreter startup ("PYTHONHASHSEED must be
        # 'random' or an integer in range ..."). Sanitize it before spawning.
        current_seed = os.environ.get("PYTHONHASHSEED", "")
        if current_seed not in ("random", "0") and not current_seed.isdigit():
            os.environ["PYTHONHASHSEED"] = "0"

        ctx = mp.get_context("spawn")
        result_queue = ctx.Queue()
        process = ctx.Process(
            target=_generate_in_subprocess,
            args=(
                system_prompt,
                user_prompt,
                max_tokens,
                temperature,
                response_format,
                self._repo_id,
                self._filename,
                self._n_gpu_layers,
                self._n_ctx,
                result_queue,
            ),
            daemon=True,
        )
        process.start()

        try:
            status, payload = result_queue.get(timeout=_INFERENCE_TIMEOUT)
        except queue.Empty as e:
            raise TimeoutError(
                f"LLM inference did not finish within {_INFERENCE_TIMEOUT:.0f}s."
            ) from e
        finally:
            _terminate_process(process, result_queue)

        if status == "error":
            raise RuntimeError(payload)
        return payload


_engine: LLMEngine | None = None


def get_engine() -> LLMEngine:
    """Return the process-wide singleton engine, creating it if needed."""
    global _engine
    if _engine is None:
        _engine = LLMEngine()
    return _engine
