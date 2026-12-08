"""Compatibility shim: do not read environment or enumerate filesystem paths."""
from .trace import configure, traced

__all__ = ["configure", "traced"]
