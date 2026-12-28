#!/usr/bin/env python3
"""Round-trip check: compile -> decompile -> recompile -> decompile.

The two decompiled outputs must be identical, and the decompiled
program must not contain unsupported-instruction placeholders.

Usage: QJSC=/path/to/qjsc python3 tools/roundtrip.py [sample.js ...]
Defaults to tests/samples/*.js.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from quickjs_ng_decompiler.decompiler import decompile
from quickjs_ng_decompiler.parser import Reader, parse

BAD_MARKERS = ("unsupported:", "stack underflow", "/* goto")


def compile_js(qjsc: str, source: Path, out: Path) -> None:
    subprocess.run(
        [qjsc, "-b", "-C", "-s", "-s", "-o", str(out), str(source)],
        check=True, capture_output=True, text=True,
    )


def decompile_file(path: Path) -> str:
    data = path.read_bytes()
    parsed = parse(data)
    reader = Reader(data)
    reader.atoms = parsed.atoms
    return decompile(parsed.root, reader.resolve_atom_index)


def check(qjsc: str, sample: Path, tmp: Path) -> str | None:
    """Return an error message, or None if the sample round-trips."""
    first_qbc = tmp / (sample.stem + ".qbc")
    compile_js(qjsc, sample, first_qbc)
    first = decompile_file(first_qbc)
    for marker in BAD_MARKERS:
        if marker in first:
            return f"decompiled output contains {marker!r}"
    recovered = tmp / (sample.stem + ".recovered.js")
    recovered.write_text(first + "\n")
    second_qbc = tmp / (sample.stem + ".rt.qbc")
    try:
        compile_js(qjsc, recovered, second_qbc)
    except subprocess.CalledProcessError as exc:
        return f"recovered source does not compile: {exc.stderr.strip()}"
    second = decompile_file(second_qbc)
    if first != second:
        return "round-trip output is not stable"
    return None


def main() -> int:
    qjsc = os.environ.get("QJSC", "qjsc")
    root = Path(__file__).resolve().parent.parent
    samples = [Path(a) for a in sys.argv[1:]] or sorted(
        (root / "tests" / "samples").glob("*.js"))
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        for sample in samples:
            error = check(qjsc, sample, Path(tmp))
            status = "ok  " if error is None else "FAIL"
            print(f"{status} {sample.name}" + (f": {error}" if error else ""))
            failures += error is not None
    print(f"{len(samples) - failures}/{len(samples)} samples round-trip")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
