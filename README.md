# quickjs-ng-decompiler

A decompiler for [QuickJS-NG](https://github.com/quickjs-ng/quickjs) bytecode:
recover readable JavaScript from compiled QuickJS-NG programs.
Built by [zelythur-lab](https://github.com/zelythur-lab).

Existing QuickJS decompilers target the original QuickJS.
[JARONA](https://github.com/RealThalesGit/JARONA) explicitly does not support
QuickJS-NG, so NG bytecode had no dedicated decompiler. This fills that gap.

## Install

```sh
pip install quickjs-ng-decompiler
```

## Usage

```sh
qjsc -b -s -s -o app.qbc app.js   # compile with QuickJS-NG, stripped
qngdec app.qbc                    # disassemble: functions, constants, instructions
qngdec -d app.qbc                 # decompile: print recovered JavaScript
```

Example — this program, compiled and stripped with `qjsc -b -s -s`:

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
```

comes back from `qngdec -d` essentially unchanged. Recovered code aims for
**identical behaviour**, not identical text: comments are gone, `x += 2`
comes back as `x = x + 2`, `switch` comes back as an if-chain, and template
literals come back as string concatenation.

## What it recovers

- Expressions, variables (`var`/`let`/`const`), objects, arrays, calls
- `if`/`else`, `while`, `for`, `for...of`, `for...in`, `do...while`,
  `break`/`continue`, ternary, `&&`/`||`
- `try`/`catch`/`finally`, closures, classes (`extends`, constructor,
  methods, getters/setters, `static`), `async`/`await`, generators, `new`
- Modules (`import`/`export`), destructuring, spread (object/array/call),
  optional chaining, default/rest parameters
- Regexp and BigInt literals

Verified by a round-trip corpus: every sample in `tests/samples/` is
compiled, decompiled, recompiled and decompiled again, and the two
decompiled outputs must match with no unsupported-instruction placeholders.
Run it yourself with `QJSC=/path/to/qjsc python3 tools/roundtrip.py`.

## Compatibility

Targets QuickJS-NG **0.19** bytecode (`BC_VERSION` 30), as produced by
`qjsc -b`. The parser verifies the file checksum and reports the bytecode
version it found.

## How it works

1. **Parse** the serialized format (`JS_WriteObject` output): atom table,
   constant pool, function metadata, instruction stream.
2. **Disassemble** using the opcode table from `quickjs-opcode.h`.
3. **Rebuild expressions** by simulating the stack machine with
   symbolic expressions instead of values.
4. **Rebuild control flow and syntax** by recognizing jump shapes and
   compiler idioms (optional chaining, destructuring, class assembly,
   `finally` subroutines, ...).

The project doubles as a learning project: each stage is documented in
plain language (Traditional Chinese) in [docs/](docs/), starting with
[docs/concepts-01.zh-TW.md](docs/concepts-01.zh-TW.md).

## License

MIT — see [LICENSE](LICENSE).
