# Changelog

## 1.21.0

- CLI: `-o`/`--output FILE` writes output to a file, `-` as the
  input filename reads bytecode from stdin, and `--version`
  prints the version.
- Empty, malformed or missing input now fails with a friendly
  `error:` message and a non-zero exit instead of a traceback
  (including an `IndexError` the parser raised on empty input).

## 1.20.0

- Official corpus baseline rises to 123/123: every official
  QuickJS-NG test file qjsc can compile standalone now round-trips
  (test_closure, test_std and test_language pass; 4 files qjsc
  itself cannot compile are skipped).
- Optional chaining tails recover (`delete a?.b["c"]`, `(a?.b)()`),
  class static/instance fields recover into the class body, sloppy
  function-name assignment and captured-variable function assignment
  recover without false declarations.
- `with` blocks and eval-created var scopes recover: scope
  resolution chains (with_get_var/with_get_ref/with_make_ref/
  with_put_var/with_delete_var plus their fallbacks) collapse to
  plain identifier references inside an emitted `with` block, and
  make_ref/put_ref_value assignments, post-inc/dec write-backs and
  assignment expressions through a reference recover.
- Strict mode is restored with a `"use strict";` directive, so
  `this` boxing and eval scope match the original.
- Declarations are no longer lost when the initializer value is
  used immediately (set_loc), when a let/var is assigned a function
  expression, or when a var initializer stays an assignment
  expression (the var declaration hoists, as var itself does).
- `for (let i ...)` loops keep the for form, preserving the
  per-iteration binding closures and eval capture; locals in an
  eval-containing function keep their original names.

## 1.19.0

- Official corpus baseline rises 111/123 -> 119/123 (test_loop,
  bug1908 and bug1355 pass).
- Explicit `return undefined;` in a branch is no longer dropped;
  it compiles to get_var 'undefined', unlike the synthetic
  `undefined` opcode before a tail return.
- Destructuring parameters with defaults recover, including empty
  patterns that bind no name (({} = eval("1")) => ..., rest
  (...[{} = ...])); the default block no longer swallows the body.
- for-in/for-of member targets with computed keys and nested
  objects (for (a[0] in obj), for (o.a.b of obj), private fields).
- return inside try/finally no longer gains a bogus catch clause.
- switch case ending in loop continue; switch end no longer
  confused with the loop increment.
- Labelled-break shape recovers as if (cond) break; empty
  if/else branches flip to a stable form.

## 1.18.0

- Object assignment destructuring, duplicate destructuring
  parameter names.

## 1.17.0

- for-in member targets (for (a.x in obj)).

## 1.16.0

- Assignment destructuring via the goto pattern.

## 1.15.0

- Assignment destructuring, duplicate parameter renaming,
  switch break/return stability.

## 1.14.0

- Official corpus baseline rises 100/123 -> 102/123.
- Rest parameter stack value, try/catch/finally artefacts,
  array index define_field.

## 1.13.0

- Official corpus baseline rises 98/123 -> 100/123.
- Destructuring parameters, aliased exports, numeric literal
  members, hoisted function declaration ordering.

## 1.12.0

- Official corpus baseline rises 95/123 -> 97/123.
- String-named imports, negative literal exponent precedence,
  spread object statements.

## 1.11.0

- Official corpus baseline rises 93/123 -> 95/123.
- Computed class methods, post-increment switch subjects.

## 1.10.0

- Official corpus baseline rises 90/123 -> 93/123.
- Duplicate block function declarations suppressed.

## 1.9.0

- Official corpus baseline rises 84/123 -> 90/123.
- Generator yield as expression, yield*, assignment expressions
  (dup+put), switch without default, regexp slash escaping,
  while/for loop form stability.

## 1.8.0

- Official corpus baseline rises 82/123 -> 84/123.
- this_func special object, computed class methods, loop increment
  filtering, try-body return trimming.

## 1.7.0

- Private class fields recovered from the fields-init function.
- `for await...of` recovery.
- `super()` constructor calls, exponent unary parenthesization,
  spread object statements.

## 1.6.0

- Official corpus baseline rises 71/123 -> 82/123.
- Closure-variable renaming for shadowed module blocks, duplicate
  function declaration suppression, empty-body return trimming,
  object-literal arrow returns, string-named exports.

## 1.5.0

- Official corpus baseline rises 60/123 -> 71/123.
- Shadowed block locals are renamed (`x$2`) instead of flattened
  into redeclarations or const reassignments.

## 1.4.0

- Official corpus baseline rises 40/123 -> 60/123.
- Namespace/default/aliased imports, module-level declarations,
  private fields, tail-call method fix, and flushing the final
  expression statement before `return_undef`.

## 1.3.0

- Official corpus baseline rises 25/123 -> 40/123.
- Statement try/catch/finally recovery (previously only the
  return-in-try shape), for-of array/object destructuring,
  computed methods, `with` variable reads, and a batch of opcodes:
  inc_loc/dec_loc/add_loc, nip/insert/dup shuffles, eval, dynamic
  import, get_super, typeof checks, iterator_close, using_*.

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
