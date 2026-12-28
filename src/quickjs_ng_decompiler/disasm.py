"""Disassembler: turn a function's bytecode bytes into readable instructions."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .opcodes import OPCODES
from .parser import Function, Module, ParseError, RegExp

# opcode numbers needed to decode the none_* formats
_OP_INDEX = {name: i for i, (name, *_rest) in enumerate(OPCODES)}


@dataclass
class Instruction:
    offset: int
    opcode: int
    name: str
    size: int
    n_pop: int
    n_push: int
    fmt: str
    operands: tuple = ()
    comment: str = ""

    def __str__(self) -> str:
        text = f"{self.offset:04x}:  {self.name:<22}"
        if self.operands:
            parts = []
            for i, o in enumerate(self.operands):
                is_target = (
                    (self.fmt.startswith("label") and i == 0)
                    or (self.fmt.startswith("atom_label") and i == 1)
                )
                if is_target:
                    parts.append(f"{o:04x}")
                elif isinstance(o, str):
                    parts.append(repr(o))
                else:
                    parts.append(str(o))
            text += " " + ", ".join(parts)
        if self.comment:
            text += f"  ; {self.comment}"
        return text.rstrip()


def _describe(value) -> str:
    if isinstance(value, Function):
        return f"<function {value.name!r}>"
    if isinstance(value, RegExp):
        return f"/{value.pattern}/"
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def disassemble(func: Function, resolve_atom) -> list[Instruction]:
    code = func.bytecode
    instructions = []
    pos = 0
    while pos < len(code):
        opcode = code[pos]
        if opcode >= len(OPCODES):
            raise ParseError(f"unknown opcode {opcode} at {pos:#x}")
        name, size, n_pop, n_push, fmt = OPCODES[opcode]
        if pos + size > len(code):
            raise ParseError(f"truncated instruction {name} at {pos:#x}")
        raw = code[pos + 1:pos + size]
        operands: tuple = ()
        comment = ""

        def u8(off=0):
            return raw[off]

        def i8(off=0):
            return struct.unpack_from("<b", raw, off)[0]

        def u16(off=0):
            return struct.unpack_from("<H", raw, off)[0]

        def i16(off=0):
            return struct.unpack_from("<h", raw, off)[0]

        def u32(off=0):
            return struct.unpack_from("<I", raw, off)[0]

        def i32(off=0):
            return struct.unpack_from("<i", raw, off)[0]

        def var_name(kind, idx):
            if kind == "arg" and idx < len(func.vardefs):
                return func.vardefs[idx].name
            if kind == "loc":
                vd_idx = func.arg_count + idx
                if vd_idx < len(func.vardefs):
                    return func.vardefs[vd_idx].name
            if kind == "var_ref" and idx < len(func.closure_vars):
                return func.closure_vars[idx].name
            return None

        if fmt == "none_int":
            operands = (opcode - _OP_INDEX["push_0"],)
        elif fmt == "npopx":
            operands = (opcode - _OP_INDEX["call0"],)
        elif fmt in ("u8",):
            operands = (u8(),)
        elif fmt == "i8":
            operands = (i8(),)
        elif fmt in ("u16", "npop"):
            operands = (u16(),)
        elif fmt == "npop_u16":
            operands = (u16(0), u16(2))
        elif fmt == "i16":
            operands = (i16(),)
        elif fmt == "i32":
            operands = (i32(),)
        elif fmt == "u32":
            operands = (u32(),)
        elif fmt == "u32x2":
            operands = (u32(0), u32(4))
        elif fmt == "label8":
            operands = (pos + 1 + i8(),)
        elif fmt == "label16":
            operands = (pos + 1 + i16(),)
        elif fmt == "label":
            operands = (pos + 1 + u32(),)
        elif fmt == "label_u16":
            operands = (pos + 1 + u32(0), u16(4))
        elif fmt in ("const8", "const"):
            idx = u8() if fmt == "const8" else u32()
            operands = (idx,)
            if idx < len(func.cpool):
                comment = _describe(func.cpool[idx])
        elif fmt == "atom":
            operands = (resolve_atom(u32()),)
        elif fmt == "atom_u8":
            operands = (resolve_atom(u32(0)), u8(4))
        elif fmt == "atom_u16":
            operands = (resolve_atom(u32(0)), u16(4))
        elif fmt in ("atom_label_u8", "atom_label_u16"):
            extra = u8(8) if fmt == "atom_label_u8" else u16(8)
            operands = (resolve_atom(u32(0)), pos + 5 + u32(4), extra)
        elif fmt in ("loc8", "loc", "arg", "var_ref"):
            idx = u8() if fmt == "loc8" else u16()
            kind = "loc" if fmt in ("loc8", "loc") else fmt
            operands = (idx,)
            found = var_name(kind, idx)
            if found is not None:
                comment = str(found)
        elif fmt in ("none_loc", "none_arg", "none_var_ref"):
            kind = fmt[5:]
            if name == "get_loc0_loc1":
                operands = (0, 1)
                names = [str(var_name("loc", i)) for i in (0, 1)]
                comment = ", ".join(n for n in names if n != "None")
            else:
                base = _OP_INDEX[f"get_{kind}0"]
                idx = (opcode - base) % 4
                operands = (idx,)
                found = var_name(kind, idx)
                if found is not None:
                    comment = str(found)

        instructions.append(Instruction(
            pos, opcode, name, size, n_pop, n_push, fmt, operands, comment,
        ))
        pos += size
    return instructions


def format_function(func: Function, resolve_atom, indent: int = 0) -> str:
    pad = "  " * indent
    lines = [
        f"{pad}function {func.name!r} kind={func.func_kind} "
        f"args={func.arg_count} vars={func.var_count} "
        f"closure={len(func.closure_vars)} cpool={len(func.cpool)} "
        f"bytecode={len(func.bytecode)}B strict={func.is_strict}"
    ]
    if func.vardefs:
        names = ", ".join(str(vd.name) for vd in func.vardefs)
        lines.append(f"{pad}  vardefs: {names}")
    for i, const in enumerate(func.cpool):
        if isinstance(const, Function):
            lines.append(f"{pad}  cpool[{i}]:")
            lines.append(format_function(const, resolve_atom, indent + 2))
        else:
            lines.append(f"{pad}  cpool[{i}] = {_describe(const)}")
    for ins in disassemble(func, resolve_atom):
        lines.append(f"{pad}  {ins}")
    return "\n".join(lines)


def format_root(root, resolve_atom) -> str:
    if isinstance(root, Module):
        lines = [
            f"module {root.name!r} requested={root.requested} "
            f"imports={root.imports} exports={root.exports}"
        ]
        lines.append(format_function(root.func, resolve_atom))
        return "\n".join(lines)
    if isinstance(root, Function):
        return format_function(root, resolve_atom)
    return _describe(root)
