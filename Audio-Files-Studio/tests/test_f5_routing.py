"""Mock test to verify TTS factory routing without loading models.

F5 and StyleTTS2 constructors are lazy, so routing is verified by
instantiation.
"""

from pathlib import Path

from bookforge.tts.f5 import F5Backend
from bookforge.tts.factory import get_backend
from bookforge.voice_profile import VoiceProfile


def test_factory_routes_to_f5():
    profile = VoiceProfile(
        backend_type="f5",
        reference_wav=Path("dummy.wav"),
        language="en",
    )
    # F5Backend.__init__ is lazy (no model load), so this is safe to instantiate.
    backend = get_backend(profile)
    assert isinstance(backend, F5Backend)
    assert backend.name == "f5"
    print("✅ Factory correctly routes to F5Backend")


def test_factory_rejects_unknown_backend():
    profile = VoiceProfile(backend_type="not-a-real-engine")
    try:
        get_backend(profile)
    except ValueError as e:
        assert "Unknown backend" in str(e)
        print("✅ Factory rejects unknown backend")
        return
    raise AssertionError("Expected ValueError for unknown backend")


if __name__ == "__main__":
    test_factory_routes_to_f5()
    test_factory_rejects_unknown_backend()
    print("✅ All routing tests passed.")
