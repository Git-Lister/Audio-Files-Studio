"""Factory-level backend routing tests.

XTTSBackend loads the Coqui model eagerly in ``__init__`` (torch + a ~2GB
checkpoint), so XTTS is only exercised through the factory's validation
step that runs before instantiation. F5 and StyleTTS2 constructors are
lazy and safe to instantiate without downloading anything.
"""

from pathlib import Path

import pytest

from bookforge.tts.f5 import F5Backend
from bookforge.tts.factory import get_backend
from bookforge.tts.styletts2 import StyleTTS2Backend
from bookforge.voice_profile import VoiceProfile


def test_get_backend_f5():
    profile = VoiceProfile(
        backend_type="f5",
        reference_wav=Path("dummy.wav"),
        language="en",
    )
    backend = get_backend(profile)
    assert isinstance(backend, F5Backend)
    assert backend.name == "f5"


def test_get_backend_styletts2():
    profile = VoiceProfile(
        backend_type="styletts2",
        reference_wav=Path("dummy.wav"),
        language="en",
    )
    backend = get_backend(profile)
    assert isinstance(backend, StyleTTS2Backend)
    assert backend.name == "styletts2"


def test_get_backend_xtts_requires_reference():
    profile = VoiceProfile(backend_type="xtts", reference_wav=None)
    with pytest.raises(ValueError, match="reference_wav is required"):
        get_backend(profile)


def test_get_backend_xtts_missing_reference_file():
    profile = VoiceProfile(
        backend_type="xtts",
        reference_wav=Path("does-not-exist.wav"),
    )
    with pytest.raises(FileNotFoundError, match="Speaker WAV not found"):
        get_backend(profile)


def test_get_backend_invalid():
    profile = VoiceProfile(backend_type="invalid_backend")
    with pytest.raises(ValueError, match="Unknown backend"):
        get_backend(profile)
