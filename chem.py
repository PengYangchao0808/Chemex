"""Compatibility import for chemex.tools.chem."""
import sys
from .tools import chem as _impl
sys.modules[__name__] = _impl
