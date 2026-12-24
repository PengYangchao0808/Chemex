"""Compatibility import for chemex.engine.gates."""
import sys
from .engine import gates as _impl
sys.modules[__name__] = _impl
