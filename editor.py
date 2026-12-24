"""Compatibility import for chemex.workbench.editor."""
import sys
from .workbench import editor as _impl
sys.modules[__name__] = _impl
