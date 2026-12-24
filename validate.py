"""Compatibility import for chemex.tools.validate."""
import sys
from .tools import validate as _impl
sys.modules[__name__] = _impl
