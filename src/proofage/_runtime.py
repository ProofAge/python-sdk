"""Facts about the process the clients run in."""

from __future__ import annotations

import sys
from typing import Any


def forked_client_options() -> dict[str, Any]:
    """Extra `httpx.Client` options for a client rebuilt in a forked child.

    macOS: reading the system proxy settings (what `trust_env` does when no proxy variable is
    set) calls into SystemConfiguration, which crashes the process after a `fork()`. The rebuilt
    client skips it, so on macOS a forked child ignores proxy variables and system proxies.
    """
    return {"trust_env": False} if sys.platform == "darwin" else {}
