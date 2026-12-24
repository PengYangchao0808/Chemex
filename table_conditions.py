"""Compatibility import for chemex.tools.table_conditions."""
import sys
from .tools import table_conditions as _impl
sys.modules[__name__] = _impl
