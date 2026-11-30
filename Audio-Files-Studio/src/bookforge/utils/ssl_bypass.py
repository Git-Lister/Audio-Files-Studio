"""Centralized SSL bypass for Kaspersky / corporate TLS interception.

Importing this module applies the bypass immediately. All patches are
process-global, so this must be imported before any network-capable
library (requests, huggingface_hub, f5_tts, llama_cpp) is used.

The application is idempotent: re-importing or calling
``apply_ssl_bypass()`` a second time is a no-op.
"""

from __future__ import annotations

import os
import ssl

import requests
from urllib3.exceptions import InsecureRequestWarning

_PATCHED = False


def apply_ssl_bypass() -> None:
    """Apply process-wide SSL verification bypasses exactly once."""
    global _PATCHED
    if _PATCHED:
        return

    # 1. Bypass SSL for standard urllib
    if hasattr(ssl, "_create_unverified_context"):
        ssl._create_default_https_context = ssl._create_unverified_context

    # 2. Bypass SSL for HuggingFace / Transformers env vars
    os.environ["HF_HUB_DISABLE_SSL_VERIFY"] = "1"
    os.environ["PYTHONHTTPSVERIFY"] = "0"

    # 3. Monkeypatch requests to globally disable SSL verification
    requests.packages.urllib3.disable_warnings(InsecureRequestWarning)
    _original_session_init = requests.Session.__init__

    def _patched_session_init(self, *args, **kwargs):
        _original_session_init(self, *args, **kwargs)
        self.verify = False

    requests.Session.__init__ = _patched_session_init
    _PATCHED = True


# Run immediately on import
apply_ssl_bypass()
