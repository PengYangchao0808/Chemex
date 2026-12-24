"""Compatibility import for chemex.workbench.review."""
import sys
from .workbench import review as _impl
sys.modules[__name__] = _impl
