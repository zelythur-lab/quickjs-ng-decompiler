# quickjs-ng-decompiler v1.20.0

The official QuickJS-NG test corpus now round-trips completely:
**123/123** test files that qjsc can compile standalone decompile
to JavaScript that recompiles and decompiles to the identical
source again (4 files qjsc itself cannot compile are skipped).

## Highlights since v1.1.0

- Multi-module bytecode files, indirect re-exports, string-named
  imports/exports
- `with` blocks, `using` / `await using`, for-await, async
  generators (`yield*`, try/finally guards)
- Destructuring parameters with defaults, rest patterns, member
  targets in for-in/for-of
- Class private/computed/static/instance fields, `super` access
- Indirect eval stays indirect; strict mode directive restored
- Switch fallthrough, labelled break, loop continue/increment
  shapes recovered faithfully

## Install

```bash
pip install git+https://github.com/zelythur-lab/quickjs-ng-decompiler
qngdec -d program.qbc
```

MIT licensed.
