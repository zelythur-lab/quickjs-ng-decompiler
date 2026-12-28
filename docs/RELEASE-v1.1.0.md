# quickjs-ng-decompiler v1.1.0

A decompiler for QuickJS-NG bytecode — recover readable JavaScript
from compiled QuickJS-NG programs.

Existing QuickJS decompilers target the original QuickJS; JARONA
explicitly does not support QuickJS-NG. This is a dedicated
decompiler for NG bytecode (0.19, BC_VERSION 30).

## Highlights

- **Arrow function recovery** via the has_prototype flag — this fixes
  `this` binding, not just cosmetics.
- **Template literal recovery** via `to_propkey` markers.
- **`switch` recovery**, including grouped cases and default.
- Full pipeline since v1.0.0: parser with checksum verification,
  disassembler (252 opcodes), and source recovery for control flow,
  try/catch/finally, closures, classes, async/generators, modules,
  destructuring, spread, optional chaining, default/rest parameters,
  regexp and BigInt literals.
- Verified by a 12-sample round-trip corpus: compile → decompile →
  recompile → decompile, outputs must match.

## Install

```sh
pip install git+https://github.com/zelythur-lab/quickjs-ng-decompiler
qngdec -d app.qbc
```

## Docs

Usage guide and concept notes (Traditional Chinese) in `docs/`,
starting with `docs/USAGE.zh-TW.md`.
