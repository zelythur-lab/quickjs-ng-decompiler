# Changelog

## 1.2.0

- Multi-module bytecode support: qjsc writes imported modules as
  concatenated objects; all of them are parsed and decompiled.
- `tools/official_corpus.py`: round-trip check against the QuickJS-NG
  official test suite. Current baseline 25/123.
- Recovery fixes found by the corpus: `arguments`/`new.target`/
  `import.meta` (special_object), `is_null`, `delete`, tail calls,
  and a crash on for-of with non-local targets.

## 1.1.0

- Arrow function recovery (via the has_prototype flag; fixes `this`
  binding compared to emitting a plain function).
- Template literal recovery (via `to_propkey` markers).
- `switch` recovery, including grouped cases and default.
- Corpus grows to 12 samples.

## 1.0.0

First public release.

- Parser and disassembler for QuickJS-NG 0.19 bytecode (BC_VERSION 30),
  with checksum verification.
- Source recovery: expressions, control flow (if/loops/for-of/for-in),
  try/catch/finally, closures, classes, async/generators, modules,
  destructuring, spread, optional chaining, default/rest parameters,
  regexp and BigInt literals.
- `qngdec` CLI: disassemble by default, `-d` to decompile.
- Round-trip corpus of 11 samples (`tools/roundtrip.py`).
