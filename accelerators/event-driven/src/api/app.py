"""Compatibility entrypoint for the demo API implementation."""

import sys

from simulator import app as _implementation

sys.modules[__name__] = _implementation
