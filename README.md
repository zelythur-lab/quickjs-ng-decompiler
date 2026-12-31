# quickjs-ng-decompiler

A decompiler for [QuickJS-NG](https://github.com/quickjs-ng/quickjs) bytecode:
recover readable JavaScript from compiled QuickJS-NG programs.
Built by [zelythur-lab](https://github.com/zelythur-lab).

Existing QuickJS decompilers target the original QuickJS.
[JARONA](https://github.com/RealThalesGit/JARONA) explicitly does not support
QuickJS-NG, so NG bytecode had no dedicated decompiler. This fills that gap.

## Install

```sh
pip install git+https://github.com/zelythur-lab/quickjs-ng-decompiler
```

Requires Python 3.10+. No runtime dependencies.

## Usage

```sh
qjsc -b -s -s -o app.qbc app.js   # compile with QuickJS-NG, stripped
qngdec app.qbc                    # disassemble: functions, constants, instructions
qngdec -d app.qbc                 # decompile: print recovered JavaScript
qngdec -d -o recovered.js app.qbc # decompile: write recovered JavaScript to a file
cat app.qbc | qngdec -d -         # read bytecode from stdin
qngdec --version                  # print version
```

### Example

This program, compiled and stripped with `qjsc -b -s -s`:

```js
class Dog extends Animal {
  speak() {
    return this.name + " barks";
  }
}
function risky(n) {
  try {
    if (n < 0) throw new Error("negative");
    return 10 / n;
  } catch (e) {
    return -1;
  } finally {
    print("done");
  }
}
const inc = (x) => x + 1;
const msg = `hello ${name}, age ${age}`;
```

comes back from `qngdec -d` essentially unchanged. Recovered code aims for
**identical behaviour**, not identical text: comments are gone, and
`x += 2` comes back as `x = x + 2`.

## What it recovers

- Expressions, variables (`var`/`let`/`const`), objects, arrays, calls
- `if`/`else`, `while`, `for`, `for...of`, `for...in`, `do...while`,
  `break`/`continue`, ternary, `&&`/`||`, `switch` (grouped cases, default)
- `try`/`catch`/`finally`, closures, classes (`extends`, constructor,
  methods, getters/setters, `static`), `async`/`await`, generators, `new`
- Arrow functions (correct `this` binding), template literals
- Modules (`import`/`export`), destructuring, spread (object/array/call),
  optional chaining, default/rest parameters
- Regexp and BigInt literals

## Compatibility

Targets QuickJS-NG **0.19** bytecode (`BC_VERSION` 30), as produced by
`qjsc -b`. The parser verifies the file checksum and reports the bytecode
version it found.

## Verification

Every sample in `tests/samples/` is compiled, decompiled, recompiled and
decompiled again; the two decompiled outputs must match with no
unsupported-instruction placeholders. Run it yourself:

```sh
QJSC=/path/to/qjsc python3 tools/roundtrip.py
PYTHONPATH=src python3 -m unittest discover -s tests
```

Against the QuickJS-NG official test suite (`tests/*.js`, 127 files),
the current round-trip pass rate is **123/123** (4 files qjsc itself
cannot compile standalone). Run it with:

```sh
QJSC=/path/to/qjsc QJS_TESTS=/path/to/quickjs/tests \
    python3 tools/official_corpus.py
```

Multi-module bytecode (qjsc writes imported modules as concatenated
objects) is supported.

## How it works

1. **Parse** the serialized format (`JS_WriteObject` output): atom table,
   constant pool, function metadata, instruction stream.
2. **Disassemble** using the opcode table from `quickjs-opcode.h`.
3. **Rebuild expressions** by simulating the stack machine with
   symbolic expressions instead of values.
4. **Rebuild control flow and syntax** by recognizing jump shapes and
   compiler idioms (optional chaining, destructuring, class assembly,
   `finally` subroutines, template literals, switch, ...).

## Documentation

The project doubles as a learning project: each stage is documented in
plain language (Traditional Chinese) in [docs/](docs/):

- [docs/USAGE.zh-TW.md](docs/USAGE.zh-TW.md) — 使用說明
- [docs/concepts-01.zh-TW.md](docs/concepts-01.zh-TW.md) — bytecode 與 stack machine
- [docs/concepts-02.zh-TW.md](docs/concepts-02.zh-TW.md) — 檔案格式、LEB128、atom、tag
- [docs/concepts-03.zh-TW.md](docs/concepts-03.zh-TW.md) — stack 上放運算式
- [docs/concepts-04.zh-TW.md](docs/concepts-04.zh-TW.md) — 跳躍形狀反推 if／迴圈
- [docs/concepts-05.zh-TW.md](docs/concepts-05.zh-TW.md) — closure、class、try
- [docs/concepts-06.zh-TW.md](docs/concepts-06.zh-TW.md) — 語法糖拆解
- [docs/concepts-07.zh-TW.md](docs/concepts-07.zh-TW.md) — round-trip 證明行為相同
- [docs/concepts-08.zh-TW.md](docs/concepts-08.zh-TW.md) — arrow、template、switch

See [CHANGELOG.md](CHANGELOG.md) for release history.

## License

MIT — see [LICENSE](LICENSE).
