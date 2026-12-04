"""Local LLM engine for optional structured-output inference."""

from __future__ import annotations

import importlib.util

from .engine import LLMEngine, get_engine
from .executor import Executor
from .reports import (
    get_run,
    list_runs,
    save_run,
    update_run_decisions,
)
from .schemas import LineDecision, ExecutorResult


def is_available() -> bool:
    """Return True if the llama-cpp-python package is installed.

    Uses ``importlib.util.find_spec`` so the parent process never executes
    ``llama_cpp/__init__.py``: importing a CUDA-enabled build can claim the
    CUDA context before PyTorch/F5-TTS gets a chance to initialise it.
    """
    return importlib.util.find_spec("llama_cpp") is not None


__all__ = [
    "LLMEngine",
    "get_engine",
    "Executor",
    "LineDecision",
    "ExecutorResult",
    "is_available",
    "save_run",
    "update_run_decisions",
    "list_runs",
    "get_run",
]