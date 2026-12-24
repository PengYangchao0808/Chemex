"""Compatibility import for chemex.tools.cross_doc."""
import sys
from .tools import cross_doc as _impl
sys.modules[__name__] = _impl
