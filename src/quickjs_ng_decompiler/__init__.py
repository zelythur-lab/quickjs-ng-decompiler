"""Decompiler for QuickJS-NG bytecode (work in progress)."""

from .parser import BytecodeFile, Function, Module, ParseError, parse

__version__ = "1.21.0"
__all__ = ["BytecodeFile", "Function", "Module", "ParseError", "parse"]
