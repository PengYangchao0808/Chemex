"""Compatibility import for chemex.workbench.p6c_review_adapter."""
import sys
from .workbench import p6c_review_adapter as _impl
sys.modules[__name__] = _impl
