"""Compatibility import for chemex.engine.si_index."""
import sys
from .engine import si_index as _impl
sys.modules[__name__] = _impl
