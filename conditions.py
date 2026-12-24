"""Compatibility import for chemex.tools.conditions."""
import sys
from .tools import conditions as _impl
sys.modules[__name__] = _impl
