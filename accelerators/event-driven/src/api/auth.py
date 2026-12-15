"""Compatibility import for the shared API authentication module."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("core.auth")
