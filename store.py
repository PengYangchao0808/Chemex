"""Compatibility import for chemex.workbench.store."""
import sys
from .workbench import store as _impl
sys.modules[__name__] = _impl
