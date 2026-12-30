"""The WM providers by their names in the config.

This is not in base.py, because the providers import base.py. No provider
can import this file.
"""

from tuicc.providers.base import Provider
from tuicc.providers.sway import SwayProvider
from tuicc.providers.i3 import I3Provider

PROVIDERS = {
    "sway": SwayProvider,
    "i3": I3Provider,
}


def build_provider(name: str) -> Provider:
    if name not in PROVIDERS:
        raise ValueError(f"Unknown provider: {name!r}. Available: {list(PROVIDERS.keys())}")
    return PROVIDERS[name]()
