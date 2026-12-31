"""Parser for QuickJS-NG serialized bytecode (JS_WriteObject output).

Format reference: quickjs.c in quickjs-ng/quickjs, BC_VERSION 30.
Layout: version u8, checksum u32, atom table, then one tagged value
(usually a function or a module).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

from .atoms import FIRST_CUSTOM_ATOM, PREDEFINED_ATOMS

BC_VERSION = 30

TAG_NAMES = {
    1: "null", 2: "undefined", 3: "false", 4: "true", 5: "int32",
    6: "float64", 7: "string", 8: "object", 9: "array", 10: "bigint",
    11: "template", 12: "function", 13: "module", 14: "typed_array",
    15: "array_buffer", 16: "shared_array_buffer", 17: "regexp",
    18: "date", 19: "object_value", 20: "object_reference",
    21: "map", 22: "set", 23: "symbol",
}

FUNC_KINDS = {0: "normal", 1: "generator", 2: "async", 3: "async_generator"}


class ParseError(Exception):
    pass


@dataclass
class VarDef:
    name: object
    scope_level: int
    scope_next: int
    var_kind: int
    is_const: bool
    is_lexical: bool
    is_captured: bool
    var_ref_idx: int | None = None


@dataclass
class ClosureVar:
    name: object
    var_idx: int
    closure_type: int
    is_const: bool
    is_lexical: bool
    var_kind: int


@dataclass
class Function:
    name: object
    flags: int
    is_strict: bool
    arg_count: int
    var_count: int
    defined_arg_count: int
    stack_size: int
    var_ref_count: int
    closure_vars: list
    cpool: list
    bytecode: bytes
    vardefs: list = field(default_factory=list)
    filename: object = None
    line_num: int | None = None
    source: bytes | None = None

    @property
    def func_kind(self) -> str:
        return FUNC_KINDS.get((self.flags >> 4) & 0x3, "unknown")

    @property
    def has_debug(self) -> bool:
        return bool(self.flags & (1 << 11))


@dataclass
class Module:
    name: object
    requested: list
    exports: list
    star_exports: list
    imports: list
    has_tla: bool
    func: Function


@dataclass
class BigInt:
    value: int

    def __repr__(self):
        return f"{self.value}n"


@dataclass
class RegExp:
    pattern: str
    bytecode: bytes


@dataclass
class BytecodeFile:
    version: int
    checksum_ok: bool
    atoms: list
    root: object
    roots: list = field(default_factory=list)  # [(root, atoms), ...]


def bc_checksum(data: bytes) -> int:
    """Same hash as bc_csum() in quickjs.c, over data after the 5-byte header."""
    h = 0
    n = len(data)
    i = 0
    while i + 4 < n:
        h = (h + struct.unpack_from("<I", data, i)[0]) & 0xFFFFFFFF
        h = (h * 0x9E370001) & 0xFFFFFFFF
        i += 4
    tail = data[i:]
    # bc_csum() only folds a tail of 1-3 bytes; a 4-byte tail is dropped
    a = tail[0] if len(tail) in (1, 2, 3) else 0
    b = tail[1] if len(tail) in (2, 3) else 0
    c = tail[2] if len(tail) == 3 else 0
    h = (h + (a | b << 8 | c << 16)) & 0xFFFFFFFF
    return (h * 0x9E370001) & 0xFFFFFFFF


class Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.atoms: list = []

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def read(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ParseError(
                f"unexpected end of data at {self.pos:#x} (wanted {n} bytes)"
            )
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u8(self) -> int:
        return self.read(1)[0]

    def u16(self) -> int:
        return struct.unpack("<H", self.read(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.read(4))[0]

    def leb128(self) -> int:
        result = 0
        shift = 0
        while True:
            byte = self.u8()
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
            shift += 7
            if shift > 63:
                raise ParseError(f"LEB128 too long at {self.pos:#x}")

    def sleb128(self) -> int:
        result = 0
        shift = 0
        while True:
            byte = self.u8()
            result |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                if byte & 0x40:
                    result -= 1 << shift
                return result
            if shift > 63:
                raise ParseError(f"signed LEB128 too long at {self.pos:#x}")

    def string(self) -> str:
        header = self.leb128()
        length, is_wide = header >> 1, header & 1
        if is_wide:
            raw = self.read(length * 2)
            return raw.decode("utf-16-le", errors="replace")
        return self.read(length).decode("utf-8", errors="replace")

    def resolve_atom_index(self, idx: int):
        """Atom index as stored inside bytecode instructions."""
        if idx & 0x80000000:  # tagged integer atom
            return idx & ~0x80000000
        if idx < FIRST_CUSTOM_ATOM:
            return PREDEFINED_ATOMS[idx]
        table_idx = idx - FIRST_CUSTOM_ATOM
        if table_idx < len(self.atoms):
            return self.atoms[table_idx]
        return f"<atom {idx}>"

    def atom(self):
        """Atom as stored in the serialized stream (bc_put_atom)."""
        v = self.leb128()
        if v & 1:
            return v >> 1
        return self.resolve_atom_index(v >> 1)

    def value(self):
        tag = self.u8()
        if tag == 1:
            return None
        if tag == 2:
            return _UNDEFINED
        if tag in (3, 4):
            return tag == 4
        if tag == 5:
            return self.sleb128()
        if tag == 6:
            return struct.unpack("<d", self.read(8))[0]
        if tag == 7:
            return self.string()
        if tag == 8:  # object
            count = self.leb128()
            return {self.atom(): self.value() for _ in range(count)}
        if tag in (9, 11):  # array / template object
            items = [self.value() for _ in range(self.leb128())]
            if tag == 11:
                self.value()  # raw strings array
            return items
        if tag == 10:  # bigint, two's complement little endian
            raw = self.read(self.leb128())
            return BigInt(int.from_bytes(raw, "little", signed=True) if raw else 0)
        if tag == 12:
            return self.function()
        if tag == 13:
            return self.module()
        if tag == 14:  # typed array
            kind = self.u8()
            count, offset = self.leb128(), self.leb128()
            return ("typed_array", kind, count, offset, self.value())
        if tag == 15:  # array buffer
            length = self.leb128()
            self.leb128()  # max byte length
            return self.read(length)
        if tag == 17:  # regexp: pattern string, then compiled bytecode string
            pattern = self.string()
            header = self.leb128()
            length, is_wide = header >> 1, header & 1
            raw = self.read(length * (2 if is_wide else 1))
            return RegExp(pattern, raw)
        if tag in (18, 19):  # date / boxed primitive
            return self.value()
        if tag == 20:  # object reference
            return ("object_reference", self.leb128())
        if tag in (21, 22):  # map / set: count then values (pairs for map)
            count = self.leb128()
            return [self.value() for _ in range(count * (2 if tag == 21 else 1))]
        if tag == 23:  # symbol
            return ("symbol", self.atom())
        raise ParseError(
            f"unknown tag {tag} ({TAG_NAMES.get(tag, '?')}) at {self.pos - 1:#x}"
        )

    def function(self) -> Function:
        flags = self.u16()
        is_strict = bool(self.u8())
        name = self.atom()
        arg_count = self.leb128()
        var_count = self.leb128()
        defined_arg_count = self.leb128()
        stack_size = self.leb128()
        var_ref_count = self.leb128()
        closure_count = self.leb128()
        cpool_count = self.leb128()
        bytecode_len = self.leb128()

        vardefs = []
        for _ in range(self.leb128()):
            vd_name = self.atom()
            scope_level = self.leb128()
            scope_next = self.leb128() - 1
            vd_flags = self.u8()
            is_captured = bool(vd_flags & 0x40)
            vardefs.append(VarDef(
                name=vd_name, scope_level=scope_level, scope_next=scope_next,
                var_kind=vd_flags & 0xF, is_const=bool(vd_flags & 0x10),
                is_lexical=bool(vd_flags & 0x20), is_captured=is_captured,
                var_ref_idx=self.leb128() if is_captured else None,
            ))

        closure_vars = []
        for _ in range(closure_count):
            cv_name = self.atom()
            var_idx = self.leb128()
            cv_flags = self.leb128()
            closure_vars.append(ClosureVar(
                name=cv_name, var_idx=var_idx,
                closure_type=cv_flags & 0x7, is_const=bool(cv_flags & 0x8),
                is_lexical=bool(cv_flags & 0x10), var_kind=(cv_flags >> 5) & 0xF,
            ))

        cpool = [self.value() for _ in range(cpool_count)]
        bytecode = self.read(bytecode_len)

        func = Function(
            name=name, flags=flags, is_strict=is_strict,
            arg_count=arg_count, var_count=var_count,
            defined_arg_count=defined_arg_count, stack_size=stack_size,
            var_ref_count=var_ref_count, closure_vars=closure_vars,
            cpool=cpool, bytecode=bytecode, vardefs=vardefs,
        )
        if func.has_debug:
            func.filename = self.atom()
            func.line_num = self.leb128()
            self.leb128()  # column
            pc2line_len = self.leb128()
            self.read(pc2line_len)
            source_len = self.leb128()
            if source_len:
                func.source = self.read(source_len)
        return func

    def module(self) -> Module:
        name = self.atom()
        requested = [self.atom() for _ in range(self.leb128())]
        exports = []
        for _ in range(self.leb128()):
            export_type = self.u8()
            if export_type == 0:  # local
                entry = ("local", self.leb128())
            else:
                entry = ("indirect", self.leb128(), self.atom())
            exports.append(entry + (self.atom(),))
        star_exports = [self.leb128() for _ in range(self.leb128())]
        imports = [
            (self.leb128(), self.atom(), self.leb128())
            for _ in range(self.leb128())
        ]
        has_tla = bool(self.u8())
        return Module(name, requested, exports, star_exports, imports,
                      has_tla, self.value())


class _Undefined:
    def __repr__(self):
        return "undefined"


_UNDEFINED = _Undefined()


def _parse_one(data: bytes, offset: int):
    if len(data) - offset < 5:
        raise ParseError("file too short to be QuickJS-NG bytecode")
    version = data[offset]
    if version != BC_VERSION:
        raise ParseError(
            f"unsupported bytecode version {version} (expected {BC_VERSION}); "
            "this may be original QuickJS or a different QuickJS-NG release"
        )
    stored_checksum = struct.unpack_from("<I", data, offset + 1)[0]
    reader = Reader(data)
    reader.pos = offset + 5
    for _ in range(reader.leb128()):
        type_byte = reader.u8()
        if type_byte & 0x80:  # constant atom reference
            if type_byte & 0x40:
                atom_id = (type_byte & 0x3F) | (reader.leb128() << 6)
            else:
                atom_id = type_byte & 0x3F
            reader.atoms.append(
                PREDEFINED_ATOMS[atom_id]
                if atom_id < len(PREDEFINED_ATOMS) else f"<atom {atom_id}>"
            )
        else:
            reader.atoms.append(reader.string())
    root = reader.value()
    checksum_ok = stored_checksum == bc_checksum(data[offset + 5:reader.pos])
    return version, checksum_ok, reader.atoms, root, reader.pos


def parse(data: bytes) -> BytecodeFile:
    """Parse one bytecode object, or several concatenated ones.

    qjsc -b writes imported modules as separate objects back to back;
    the last one is the entry module.
    """
    if not data:
        raise ParseError("empty input: not a QuickJS-NG bytecode file")
    roots = []
    offset = 0
    version = checksum_ok = None
    while offset < len(data):
        version, ok, atoms, root, offset = _parse_one(data, offset)
        checksum_ok = ok if checksum_ok is None else checksum_ok and ok
        roots.append((root, atoms))
    root, atoms = roots[-1]
    return BytecodeFile(version, checksum_ok, atoms, root, roots)
