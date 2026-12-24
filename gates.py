"""Compatibility import for chemex.engine.eligibility."""
import sys
from .engine import eligibility as _impl
sys.modules[__name__] = _impl
