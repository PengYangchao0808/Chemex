"""Compatibility import for chemex.engine.triage."""
import sys
from .engine import triage as _impl
sys.modules[__name__] = _impl
