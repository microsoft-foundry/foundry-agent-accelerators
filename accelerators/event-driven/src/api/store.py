"""Compatibility import for the shared API storage module."""

import importlib
import sys

sys.modules[__name__] = importlib.import_module("core.store")
