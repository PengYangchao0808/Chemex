"""Compatibility import for chemex.workbench.workbench_api."""
import sys
from .workbench import workbench_api as _impl
sys.modules[__name__] = _impl
