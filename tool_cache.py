"""Compatibility import for chemex.tools.tool_cache."""
import sys
from .tools import tool_cache as _impl
sys.modules[__name__] = _impl
