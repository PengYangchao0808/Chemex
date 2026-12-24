"""Compatibility import for chemex.tools.vision_molparser."""
import sys
from .tools import vision_molparser as _impl
sys.modules[__name__] = _impl
