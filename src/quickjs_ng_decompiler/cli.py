"""Command line interface: qngdec <file.qbc>"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .decompiler import decompile
from .disasm import format_root
from .parser import ParseError, Reader, parse


def _read_input(path: str) -> bytes:
    if path == "-":
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        data = stream.read()
        return data.encode() if isinstance(data, str) else data
    with open(path, "rb") as fh:
        return fh.read()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="qngdec",
        description="Disassemble or decompile QuickJS-NG bytecode",
    )
    ap.add_argument("file", nargs="?",
                    help="bytecode file produced by qjsc -b (use - for stdin)")
    ap.add_argument("-d", "--decompile", action="store_true",
                    help="print recovered JavaScript instead of disassembly")
    ap.add_argument("-o", "--output", metavar="FILE",
                    help="write output to FILE instead of stdout (use - for stdout)")
    ap.add_argument("--version", action="version",
                    version=f"qngdec {__version__}")
    args = ap.parse_args(argv)
    if args.file is None:
        ap.error("the following arguments are required: file")
    try:
        data = _read_input(args.file)
    except OSError as exc:
        where = "stdin" if args.file == "-" else repr(args.file)
        print(f"error: cannot read {where}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    if not data:
        where = "stdin" if args.file == "-" else repr(args.file)
        print(f"error: {where} is empty: not a QuickJS-NG bytecode file",
              file=sys.stderr)
        return 1
    try:
        parsed = parse(data)
        lines = [
            f"QuickJS-NG bytecode version {parsed.version}, "
            f"{len(parsed.atoms)} custom atoms, "
            f"checksum {'ok' if parsed.checksum_ok else 'MISMATCH'}"
        ]
        for root, atoms in parsed.roots:
            reader = Reader(data)
            reader.atoms = atoms
            if len(parsed.roots) > 1:
                lines.append(f"// module: {getattr(root, 'name', None)}")
            if args.decompile:
                lines.append(decompile(root, reader.resolve_atom_index))
            else:
                lines.append(format_root(root, reader.resolve_atom_index))
        output = "\n".join(lines) + "\n"
    except ParseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # malformed input must not dump a traceback
        print(f"error: not a valid QuickJS-NG bytecode file: {exc}",
              file=sys.stderr)
        return 1
    if args.output and args.output != "-":
        try:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(output)
        except OSError as exc:
            print(f"error: cannot write {args.output!r}: "
                  f"{exc.strerror or exc}", file=sys.stderr)
            return 1
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
