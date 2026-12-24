"""Compatibility import for chemex.tools.legacy."""
import sys
from .tools import legacy as _impl
sys.modules[__name__] = _impl
