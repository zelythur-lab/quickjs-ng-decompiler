# quickjs-ng-decompiler

A decompiler for [QuickJS-NG](https://github.com/quickjs-ng/quickjs) bytecode,
built by [zelythur-lab](https://github.com/zelythur-lab).

> Status: work in progress. Nothing here decompiles anything yet.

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
and [docs/concepts-01.zh-TW.md](docs/concepts-01.zh-TW.md) for the first
concept notes (Traditional Chinese).

## License

To be decided before the first release.
