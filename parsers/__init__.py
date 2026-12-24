"""Compatibility namespace for parser imports."""
import sys
from ..tools.parsers import docling_adapter, scheme_filter
sys.modules[__name__ + ".docling_adapter"] = docling_adapter
sys.modules[__name__ + ".scheme_filter"] = scheme_filter
