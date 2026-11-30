"""Tests for the LLM engine's subprocess inference (in-process, fake llama_cpp)."""

from __future__ import annotations

import queue
import sys
from types import ModuleType

from bookforge.llm import engine


class FakeLlama:
    def __init__(self, **kwargs):
        pass

    @classmethod
    def from_pretrained(cls, **kwargs):
        return cls()

    def create_chat_completion(self, **kwargs):
        return {"choices": [{"message": {"content": '{"line_decisions": []}'}}]}


def _install_fake_llama_cpp(llama_cls) -> None:
    mod = ModuleType("llama_cpp")
    mod.Llama = llama_cls
    sys.modules["llama_cpp"] = mod


def test_generate_in_subprocess_returns_valid_json():
    _install_fake_llama_cpp(FakeLlama)
    q: queue.Queue = queue.Queue()

    engine._generate_in_subprocess(
        "system", "user", 1536, 0.0, {"type": "json_object"},
        "repo", "file.gguf", -1, 8192, q,
    )

    status, payload = q.get_nowait()
    assert status == "ok"
    assert payload == '{"line_decisions": []}'


def test_generate_in_subprocess_reports_errors():
    class BrokenLlama(FakeLlama):
        def create_chat_completion(self, **kwargs):
            raise RuntimeError("boom")

    _install_fake_llama_cpp(BrokenLlama)
    q: queue.Queue = queue.Queue()

    engine._generate_in_subprocess(
        "system", "user", 1536, 0.0, None,
        "repo", "file.gguf", -1, 8192, q,
    )

    status, payload = q.get_nowait()
    assert status == "error"
    assert "boom" in payload
