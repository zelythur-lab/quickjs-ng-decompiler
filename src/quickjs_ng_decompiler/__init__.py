"""Decompiler for QuickJS-NG bytecode (work in progress)."""

from .parser import BytecodeFile, Function, Module, ParseError, parse

__version__ = "0.4.0.dev0"
__all__ = ["BytecodeFile", "Function", "Module", "ParseError", "parse"]
