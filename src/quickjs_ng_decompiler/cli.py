"""Command line interface: qngdec <file.qbc>"""

from __future__ import annotations

import argparse
import sys

from .decompiler import decompile
from .disasm import format_root
from .parser import ParseError, Reader, parse


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="qngdec",
        description="Disassemble QuickJS-NG bytecode (decompiler WIP)",
    )
    ap.add_argument("file", help="bytecode file produced by qjsc -b")
    ap.add_argument("-d", "--decompile", action="store_true",
                    help="print recovered JavaScript instead of disassembly")
    args = ap.parse_args(argv)
    with open(args.file, "rb") as fh:
        data = fh.read()
    try:
        parsed = parse(data)
    except ParseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"QuickJS-NG bytecode version {parsed.version}, "
        f"{len(parsed.atoms)} custom atoms, "
        f"checksum {'ok' if parsed.checksum_ok else 'MISMATCH'}"
    )
    for root, atoms in parsed.roots:
        reader = Reader(data)
        reader.atoms = atoms
        if len(parsed.roots) > 1:
            name = getattr(root, "name", None)
            print(f"// module: {name}")
        if args.decompile:
            print(decompile(root, reader.resolve_atom_index))
        else:
            print(format_root(root, reader.resolve_atom_index))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
