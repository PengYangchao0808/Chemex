"""Compatibility import for chemex.tools.util."""
import sys
from .tools import util as _impl
sys.modules[__name__] = _impl
