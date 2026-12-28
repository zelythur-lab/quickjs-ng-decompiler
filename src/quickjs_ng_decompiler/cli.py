"""Command line interface: qngdec <file.qbc>"""

from __future__ import annotations

import argparse
import sys

from .disasm import format_root
from .parser import ParseError, Reader, parse


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="qngdec",
        description="Disassemble QuickJS-NG bytecode (decompiler WIP)",
    )
    ap.add_argument("file", help="bytecode file produced by qjsc -b")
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
    reader = Reader(data)
    reader.atoms = parsed.atoms
    print(format_root(parsed.root, reader.resolve_atom_index))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
