# quickjs-ng-decompiler

A decompiler for [QuickJS-NG](https://github.com/quickjs-ng/quickjs) bytecode,
built by [zelythur-lab](https://github.com/zelythur-lab).

> Status: work in progress. The parser, disassembler (v0.1) and straight-line (v0.2) and control-flow
> (v0.3) and advanced syntax (v0.4: try/catch/finally, closures,
> classes, async/await, generators) and modules/edge syntax
> (v0.5: import/export, destructuring, spread, optional chaining,
> default/rest parameters), verified by a round-trip corpus
> (v0.6: 11 samples, `tools/roundtrip.py`)
> recovery work on QuickJS-NG 0.19 bytecode (BC_VERSION 30).

## Usage

```sh
qjsc -b -s -s -o app.qbc app.js   # compile with QuickJS-NG, stripped
pip install .                     # or: PYTHONPATH=src python3 -m quickjs_ng_decompiler
qngdec app.qbc                    # print functions, constants, instructions
qngdec -d app.qbc                 # print recovered JavaScript
```

## Why

Existing QuickJS decompilers target the original QuickJS.
[JARONA](https://github.com/RealThalesGit/JARONA) explicitly does not support
QuickJS-NG, so NG bytecode currently has no dedicated decompiler.
This project fills that gap, and doubles as a learning project:
every stage is documented in plain language as it is built.

## Plan

1. **Parse** the serialized bytecode format (`JS_WriteObject` output):
   atoms, constant pool, function metadata, instruction stream.
2. **Disassemble** instructions using the opcode table from
   `quickjs-opcode.h` (name, size, stack effect, operand format).
3. **Rebuild expressions** by simulating the stack machine.
4. **Rebuild control flow** (if / loops / try) from jump targets.
5. **Emit JavaScript** and round-trip test: decompile, recompile,
   compare behaviour on a test corpus.

See [docs/roadmap.zh-TW.md](docs/roadmap.zh-TW.md) for the detailed roadmap
and the concept notes in [docs/](docs/) (Traditional Chinese).

## License

To be decided before the first release.
