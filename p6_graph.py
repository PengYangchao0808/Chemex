"""Compatibility import for chemex.engine.graph_model."""
import sys
from .engine import graph_model as _impl
sys.modules[__name__] = _impl
