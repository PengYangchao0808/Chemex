"""Compatibility import for chemex.tools.markush_pipeline."""
import sys
from .tools import markush_pipeline as _impl
sys.modules[__name__] = _impl
