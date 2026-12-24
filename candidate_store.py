"""Compatibility import for chemex.tools.candidate_store."""
import sys
from .tools import candidate_store as _impl
sys.modules[__name__] = _impl
