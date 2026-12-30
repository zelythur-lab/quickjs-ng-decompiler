#!/usr/bin/env python3
"""Round-trip the QuickJS-NG official test suite.

Usage:
    QJSC=/path/to/qjsc QJS_TESTS=/path/to/quickjs/tests \
        python3 tools/official_corpus.py [--verbose]

Each tests/*.js file is compiled stripped, decompiled, recompiled and
decompiled again. A file passes when both decompiled outputs match and
contain no unsupported/goto placeholders. Files qjsc itself cannot
compile (modules with imports, syntax probes) are counted separately.
"""
import os
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from quickjs_ng_decompiler.decompiler import decompile  # noqa: E402
from quickjs_ng_decompiler.parser import Module, Reader, parse  # noqa: E402

BAD = ("unsupported:", "stack underflow", "/* goto", "/* switch */")


def recover(qjsc, src_path, tmp, tag, force_module=None):
    qbc = pathlib.Path(tmp) / f"{tag}.qbc"
    text = pathlib.Path(src_path).read_text(errors="ignore")
    module = any(line.startswith(("import ", "export "))
                 for line in text.splitlines())
    if force_module is True:
        mode = ["-m"]
    elif force_module is False:
        # recompile recovered code in the same mode as the original:
        # qjsc autodetect would flip a sloppy script whose recovered
        # form happens to be strict-compatible into a module
        mode = ["-C"]
    else:
        mode = ["-m"] if module else []
    proc = subprocess.run(
        [qjsc, "-b"] + mode +
        ["-s", "-s", "-o", str(qbc), str(src_path)],
        capture_output=True, text=True)
    if proc.returncode != 0:
        first = (proc.stderr.strip().splitlines() or [""])[0]
        return None, f"qjsc cannot compile: {first}", None
    try:
        data = qbc.read_bytes()
        parsed = parse(data)
        reader = Reader(data)
        reader.atoms = parsed.atoms
        out = decompile(parsed.root, reader.resolve_atom_index)
    except Exception as exc:  # decompiler crash is a failure, not a skip
        return None, f"crash: {type(exc).__name__}: {exc}", None
    return out, None, isinstance(parsed.root, Module)


def main():
    qjsc = os.environ.get("QJSC", "qjsc")
    tests = pathlib.Path(os.environ.get("QJS_TESTS", "tests"))
    verbose = "--verbose" in sys.argv
    files = sorted(tests.glob("*.js"))
    passed, skipped, failures = 0, 0, []
    with tempfile.TemporaryDirectory() as tmp:
        # recovered modules import ./assert.js; make it resolvable
        for dep in tests.glob("*.js"):
            (pathlib.Path(tmp) / dep.name).write_bytes(dep.read_bytes())
        for f in files:
            first, err, is_module = recover(qjsc, f, tmp, "a")
            if err and err.startswith("qjsc cannot compile"):
                skipped += 1
                continue
            if err:
                failures.append((f.name, err))
                continue
            recovered = pathlib.Path(tmp) / "recovered.js"
            recovered.write_text(first)
            second, err, _ = recover(qjsc, recovered, tmp, "b",
                                     force_module=is_module)
            if err:
                failures.append((f.name, f"recovered does not compile: {err}"))
            elif any(b in first for b in BAD):
                bad = [b for b in BAD if b in first][0]
                failures.append((f.name, f"placeholder: {bad}"))
            elif first != second:
                failures.append((f.name, "round-trip not stable"))
            else:
                passed += 1
    total = passed + len(failures)
    print(f"official corpus: {passed}/{total} round-trip "
          f"({skipped} skipped: qjsc cannot compile)")
    if verbose or failures:
        for name, why in failures:
            print(f"  FAIL {name}: {why}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
