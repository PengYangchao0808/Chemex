"""Compatibility import for chemex.tools.cache."""
import sys
from .tools import cache as _impl
sys.modules[__name__] = _impl
