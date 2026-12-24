"""Compatibility import for chemex.workbench.autostart."""
import sys
from .workbench import autostart as _impl
sys.modules[__name__] = _impl
