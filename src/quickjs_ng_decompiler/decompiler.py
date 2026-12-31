"""Straight-line source recovery (v0.2): simulate the stack machine.

Each instruction pops expression objects and pushes new ones, so the
stack holds partially rebuilt source instead of runtime values.
Control flow (jumps) is v0.3; unknown instructions become comments
and the stack is adjusted by their declared pop/push counts.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .disasm import disassemble
from .parser import BigInt, Function, Module, RegExp

# JS operator precedence, higher binds tighter
BINARY = {
    "pow": ("**", 14), "mul": ("*", 13), "div": ("/", 13), "mod": ("%", 13),
    "add": ("+", 12), "sub": ("-", 12),
    "shl": ("<<", 11), "sar": (">>", 11), "shr": (">>>", 11),
    "lt": ("<", 10), "lte": ("<=", 10), "gt": (">", 10), "gte": (">=", 10),
    "in": ("in", 10), "instanceof": ("instanceof", 10),
    "eq": ("==", 9), "neq": ("!=", 9),
    "strict_eq": ("===", 9), "strict_neq": ("!==", 9),
    "and": ("&", 8), "xor": ("^", 7), "or": ("|", 6),
}
UNARY = {
    "neg": "-", "plus": "+", "lnot": "!", "not": "~",
    "typeof": "typeof ", "void": "void ",
}
IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


@dataclass
class Expr:
    text: str
    prec: int = 20
    props: list | None = None  # object literal / class under construction
    func: object = None  # Function object for function expressions
    template: bool = False  # came from to_propkey (template literal part)
    global_eval: bool = False  # bare global `eval` loaded by get_var
    explicit_undef: bool = False  # source `undefined`, not the opcode
    ref_name: str | None = None  # identifier of a make_ref pair (atom slot)
    ref_decl: str = ""  # "var " when the ref target is a var declaration

    def wrap(self, min_prec: int) -> str:
        return f"({self.text})" if self.prec < min_prec else self.text


def _callee_text(callee: Expr) -> str:
    # A plain call of the bare global eval is indirect eval: direct
    # eval(x) compiles to OP_eval, never to call. Keep it indirect so
    # the recovered code does not gain access to the local scope.
    if callee.global_eval:
        return "(0, eval)"
    return callee.wrap(18)


def _super_member(key: Expr) -> str:
    # push_atom_value arrives as a quoted string literal
    if key.text.startswith('"'):
        try:
            name = json.loads(key.text)
        except Exception:
            name = None
        if name is not None and IDENT.match(name):
            return f"super.{name}"
    return f"super[{key.text}]"


def _method_parts(text: str):
    """Split a recovered function into (prefix, params, body) for use
    as a method definition: async/* /async * prefix, '(...)' params
    and a '{...}' body. Returns None if the shape is not recognised.
    """
    prefix = ""
    rest = text
    for kw, pfx in (("async function*", "async *"),
                    ("function*", "*"),
                    ("async function", "async "),
                    ("function", "")):
        if rest.startswith(kw):
            prefix = pfx
            rest = rest[len(kw):].lstrip()
            # drop an optional function name before the params
            if rest and not rest.startswith("("):
                paren = rest.find("(")
                if paren < 0:
                    return None
                rest = rest[paren:]
            break
    else:
        params, sep, body = rest.partition(" => ")
        if not sep:
            return None
        if params.startswith("async "):
            prefix = "async "
            params = params[6:]
        if not body.startswith("{"):
            body = f"{{ return {body}; }}"
        return prefix, params, body
    if not rest.startswith("("):
        return None
    depth = 0
    for idx, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                params = rest[:idx + 1]
                body = rest[idx + 1:].strip()
                if body.startswith("{"):
                    return prefix, params, body
                return None
    return None


def literal(value) -> Expr:
    if value is None:
        return Expr("null")
    if value is True:
        return Expr("true")
    if value is False:
        return Expr("false")
    if isinstance(value, str):
        return Expr(json.dumps(value, ensure_ascii=False))
    if isinstance(value, float):
        if value != value:
            return Expr("NaN")
        if value == float("inf"):
            return Expr("Infinity")
        if value == float("-inf"):
            return Expr("-Infinity")
        return Expr(repr(value))
    if isinstance(value, int):
        return Expr(str(value))
    if isinstance(value, list):
        inner = ", ".join(literal(v).text for v in value)
        return Expr(f"[{inner}]")
    if isinstance(value, dict):
        inner = ", ".join(
            f"{k if isinstance(k, str) and IDENT.match(k) else json.dumps(str(k))}: {literal(v).text}"
            for k, v in value.items()
        )
        return Expr("{" + inner + "}")
    if isinstance(value, BigInt):
        return Expr(f"{value.value}n")
    if isinstance(value, RegExp):
        return Expr(f"/{value.pattern}/")
    return Expr(f"/* {value!r} */")


@dataclass
class _Frame:
    func: Function
    resolve_atom: object
    stack: list = field(default_factory=list)
    statements: list = field(default_factory=list)
    declared: dict = field(default_factory=dict)  # global name -> var/let/const
    local_declared: set = field(default_factory=set)
    skip_drops: int = 0
    skip_indices: set = field(default_factory=set)
    loc_rename: dict = field(default_factory=dict)
    pending_decl: set = field(default_factory=set)  # set_loc_uninitialized
    var_ref_rename: dict = field(default_factory=dict)
    arg_rename: dict = field(default_factory=dict)
    emitted_funcs: set = field(default_factory=set)

    def pop(self) -> Expr:
        return self.stack.pop() if self.stack else Expr("/* stack underflow */")

    def pop_n(self, n: int) -> list:
        items = [self.pop() for _ in range(n)]
        return items[::-1]

    def arg_name(self, idx: int) -> str:
        if idx in self.arg_rename:
            return self.arg_rename[idx]
        if idx < len(self.func.vardefs) and \
                self.func.vardefs[idx].name is not None:
            return str(self.func.vardefs[idx].name)
        return f"arg{idx}"

    def loc_name(self, idx: int) -> str:
        if idx in self.loc_rename:
            return self.loc_rename[idx]
        vd_idx = self.func.arg_count + idx
        if vd_idx < len(self.func.vardefs) and \
                self.func.vardefs[vd_idx].name is not None:
            return str(self.func.vardefs[vd_idx].name)
        return f"loc{idx}"

    def loc_is_const(self, idx: int) -> bool:
        vd_idx = self.func.arg_count + idx
        return vd_idx < len(self.func.vardefs) and self.func.vardefs[vd_idx].is_const

    def loc_var_kind(self, idx: int) -> int:
        vd_idx = self.func.arg_count + idx
        if vd_idx < len(self.func.vardefs):
            return self.func.vardefs[vd_idx].var_kind
        return 0

    def loc_kind(self, idx: int) -> str:
        # var locals are not lexical: emitting let for them changes
        # the recompiled shape (var gets add_loc/inc_loc, let gets
        # checked accesses) and loses hoisting out of blocks
        vd_idx = self.func.arg_count + idx
        if vd_idx < len(self.func.vardefs):
            vd = self.func.vardefs[vd_idx]
            if vd.is_const:
                return "const"
            return "let" if vd.is_lexical else "var"
        return "let"

    def var_ref_name(self, idx: int) -> str:
        if idx in self.var_ref_rename:
            return self.var_ref_rename[idx]
        if idx < len(self.func.closure_vars):
            return str(self.func.closure_vars[idx].name)
        return f"var_ref{idx}"



def _template_join(left: Expr, right: Expr) -> Expr:
    def segment(expr: Expr) -> str:
        if expr.text.startswith("`"):
            return expr.text[1:-1]
        if expr.text.startswith('"'):
            try:
                raw = json.loads(expr.text)
                return raw.replace("\\", "\\\\").replace("`", "\\`") \
                    .replace("${", "\\${")
            except Exception:
                pass
        return "${" + expr.text + "}"
    return Expr("`" + segment(left) + segment(right) + "`", template=True)


def _negate(cond: Expr) -> str:
    flips = {"===": "!==", "!==": "===", "==": "!=", "!=": "==",
             "<=": ">", ">=": "<", "<": ">=", ">": "<="}
    for op, flipped in flips.items():
        marker = f" {op} "
        if marker in cond.text and cond.prec == 10 or (
            marker in cond.text and cond.prec == 9
        ):
            return cond.text.replace(marker, f" {flipped} ", 1)
    if cond.text.startswith("!") and cond.prec == 15:
        return cond.text[1:]
    return f"!({cond.text})"


def _is_jump(name: str) -> bool:
    return name.startswith(("if_false", "if_true", "goto"))


def _is_abrupt_target(loops, target) -> bool:
    """True when a goto to target is a break/continue of the innermost
    loop (or switch), not a structural jump over an else branch or a
    try/catch normal exit.  Such a goto must stay in the recovered
    body or the break/continue is silently lost."""
    if not loops or target is None:
        return False
    ctx = loops[-1]
    return target in (ctx.get("end"), ctx.get("head"),
                      ctx.get("continue"), ctx.get("switch_end")) \
        and target not in (None, -1, -2)


def _scope_get_name(frame, ins):
    """Name of a get_loc/get_arg/get_var_ref, or None for other ops."""
    if ins.name.startswith("get_loc") and ins.name != "get_loc0_loc1":
        return frame.loc_name(ins.operands[0])
    if ins.name.startswith("get_arg"):
        return frame.arg_name(ins.operands[0])
    if ins.name.startswith("get_var_ref"):
        return frame.var_ref_name(ins.operands[0])
    return None


def _parse_scope_chain(frame, instructions, i):
    """Parse a with/var scope resolution chain starting at i.

    Inside a `with` block (or a function containing a direct eval,
    which creates a <var> scope), every identifier reference compiles
    to a chain that probes each scope object in turn and falls back
    to the statically resolved binding:

        get_loc <with>; with_get_var 'x', L, 1
        get_loc <var>;  with_get_var 'x', L, 0
        get_var 'x'          (or get_loc/get_arg/get_var_ref)
    L:

    The with_* op jumps to L when the scope object has the property;
    otherwise execution falls through to the next probe.  The whole
    chain is one identifier reference, so it collapses to the plain
    name (the enclosing `with` block, emitted by _process, restores
    the dynamic resolution on recompile).

    Returns (kind, name, end_idx, fallback_ins) or None.  kind is
    the with_* suffix: get_var, get_var_undef, get_ref, make_ref,
    put_var or delete_var.
    """
    j = i
    kind = name = None
    while j < len(instructions):
        ins = instructions[j]
        scope = _scope_get_name(frame, ins)
        if scope is not None and scope.startswith("<") \
                and j + 1 < len(instructions) \
                and instructions[j + 1].name.startswith("with_"):
            j += 1
            continue
        if ins.name.startswith("with_"):
            this_kind = ins.name[len("with_"):]
            this_name = str(ins.operands[0])
            if kind is None:
                kind, name = this_kind, this_name
            elif (this_kind, this_name) != (kind, name):
                return None
            j += 1
            continue
        break
    if kind is None or j >= len(instructions):
        return None
    fallback = instructions[j]
    if kind in ("get_var", "get_var_undef"):
        if not fallback.name.startswith(
                ("get_var", "get_loc", "get_arg")):
            return None
        return kind, name, j + 1, fallback
    if kind == "get_ref":
        # fallback: undefined; get_X  (this = undefined)
        if fallback.name == "undefined" and j + 1 < len(instructions) \
                and instructions[j + 1].name.startswith(
                    ("get_var", "get_loc", "get_arg")):
            return kind, name, j + 2, instructions[j + 1]
        if fallback.name.startswith(("get_var", "get_loc", "get_arg")):
            return kind, name, j + 1, fallback
        return None
    if kind == "make_ref":
        if fallback.name not in ("make_var_ref", "make_loc_ref",
                                 "make_arg_ref", "make_var_ref_ref"):
            return None
        return kind, name, j + 1, fallback
    if kind == "put_var":
        if not fallback.name.startswith(
                ("put_var", "put_loc", "put_arg")):
            return None
        return kind, name, j + 1, fallback
    if kind == "delete_var":
        if fallback.name != "delete_var":
            return None
        return kind, name, j + 1, fallback
    return None


def _with_body_end(frame, instructions, body_lo, hi, with_idx, by_offset):
    """End index (exclusive) of a `with` body starting at body_lo.

    There is no explicit end marker unless the with scope is captured
    by a closure (close_loc).  Otherwise the body is exactly the
    statements whose identifier chains probe this <with> local, so
    take the last such chain and extend over the rest of its
    statement and any structure (if/else, loop, try) that contains
    it, judged by forward conditional-jump targets.
    """
    last = None
    for k in range(body_lo, hi):
        ins = instructions[k]
        if k == body_lo and ins.name.startswith("with_"):
            last = k
        elif ins.name.startswith("get_loc") and ins.operands \
                and ins.operands[0] == with_idx \
                and k + 1 < hi \
                and instructions[k + 1].name.startswith("with_"):
            last = k
    if last is None:
        return body_lo
    # a captured with scope is closed explicitly after its last use
    for k in range(last, hi):
        ins = instructions[k]
        if ins.name == "close_loc" and ins.operands \
                and ins.operands[0] == with_idx:
            return k + 1
    chain = _parse_scope_chain(frame, instructions, last)
    end = chain[2] if chain else last + 1
    # simulated stack depth at the last chain, for statement-end
    # detection during completion extension below
    depth = 0
    k = body_lo
    while k < last:
        parsed = _parse_scope_chain(frame, instructions, k)
        if parsed is not None:
            depth += {"get_var": 1, "get_var_undef": 1, "get_ref": 2,
                      "make_ref": 2, "put_var": -1,
                      "delete_var": 1}[parsed[0]]
            k = parsed[2]
        else:
            depth += instructions[k].n_push - instructions[k].n_pop
            k += 1
    chain_depth = depth
    if chain:
        depth += {"get_var": 1, "get_var_undef": 1, "get_ref": 2,
                  "make_ref": 2, "put_var": -1,
                  "delete_var": 1}[chain[0]]
    structural = end
    stop_after = ("drop", "put_ref_value", "put_field", "put_array_el",
                  "return", "return_undef", "return_async", "throw",
                  "inc_loc", "dec_loc", "add_loc", "iterator_close",
                  "close_loc", "define_func")
    while end < hi:
        # structures containing the last chain extend to their target
        for k in range(body_lo, end):
            ins = instructions[k]
            if (ins.name.startswith(("if_false", "if_true"))
                    or ins.name == "catch") and ins.operands:
                target_idx = by_offset.get(ins.operands[0])
                if target_idx is not None and end < target_idx <= hi:
                    structural = max(structural, target_idx)
        ins = instructions[end]
        parsed = _parse_scope_chain(frame, instructions, end)
        if parsed is not None:
            depth += {"get_var": 1, "get_var_undef": 1, "get_ref": 2,
                      "make_ref": 2, "put_var": -1,
                      "delete_var": 1}[parsed[0]]
            end = parsed[2]
            continue
        depth += ins.n_push - ins.n_pop
        end += 1
        if end <= structural:
            continue
        if ins.name in stop_after \
                or ins.name.startswith(("put_loc", "put_arg",
                                        "put_var_ref", "put_var")):
            if depth <= chain_depth:
                break
        elif ins.name.startswith("goto") and ins.operands \
                and ins.operands[0] < ins.offset \
                and body_lo < len(instructions) \
                and ins.operands[0] >= instructions[body_lo].offset:
            break  # loop back-edge: the loop is the last statement
    return end


def _eval_ref_exprs(frame, instructions, lo, hi):
    """Evaluate instructions[lo:hi] as reference subexpressions.

    A member destructuring target pushes its object (and key)
    before the value arrives, e.g. [o.x] = ... compiles to
    get_var o; for_of_next; drop; put_field 'x'.  Those pushes
    are a plain expression segment; recover them on a fresh stack.
    Returns the list of Exprs, or None if the segment is not a
    clean expression (statements, placeholders)."""
    while lo < hi and instructions[lo].name == "drop":
        lo += 1
    if lo >= hi:
        return []
    saved = frame.stack
    frame.stack = []
    try:
        statements = _process(frame, instructions, lo, hi, 0, [])
        exprs = list(frame.stack)
    finally:
        frame.stack = saved
    if statements or any(
            "stack underflow" in e.text or "/* goto" in e.text
            or "unsupported:" in e.text for e in exprs):
        return None
    return exprs


def _member_target(frame, instructions, lo, hi, put_ins,
                   private_name=None):
    """Recover a member target text (o.x / o[k] / this.#x) from
    the reference segment instructions[lo:hi] and its put op."""
    exprs = _eval_ref_exprs(frame, instructions, lo, hi)
    if exprs is None:
        return None
    if put_ins.name == "put_field" and len(exprs) == 1:
        field = str(put_ins.operands[0])
        if IDENT.match(field):
            return f"{exprs[0].wrap(18)}.{field}"
        return f"{exprs[0].wrap(18)}[{json.dumps(field)}]"
    if put_ins.name == "put_array_el" and len(exprs) == 2:
        return f"{exprs[0].wrap(18)}[{exprs[1].text}]"
    if put_ins.name == "put_private_field" and len(exprs) == 1 \
            and private_name:
        return f"{exprs[0].wrap(18)}.{private_name}"
    return None


def _array_pattern_names(frame, instructions, j, hi, indent, loops,
                         by_offset):
    """Parse for_of_next/drop/put segments up to iterator_close.

    Returns (names, index_of_iterator_close). Handles holes, rest
    elements (array_from 0) and defaults (dup; is_undefined;
    if_false L; drop; <default>; L: put_x).  Member targets
    ([o.x, a[0]] = ...) push the reference before for_of_next
    and store with put_field/put_array_el/put_private_field.
    """
    names = []
    pending_default = None
    rest_next = False
    element_open = False
    filled = True
    ref_lo = j
    pending_ref = None
    while j < hi and instructions[j].name != "iterator_close":
        ins = instructions[j]
        if ins.name == "for_of_next":
            if element_open and not filled:
                names.append("")
            # reference segment for this element sits before the
            # for_of_next; a rest element's segment ends with the
            # array_from 0; push_0 rest marker instead
            ref_hi = j
            if rest_next and ref_hi - ref_lo >= 2 \
                    and instructions[ref_hi - 2].name == "array_from" \
                    and instructions[ref_hi - 1].name == "push_0":
                ref_hi -= 2
            pending_ref = (ref_lo, ref_hi)
            element_open = True
            filled = False
            j += 1
            continue
        if ins.name == "dup" and j + 3 < hi and \
                instructions[j + 1].name == "is_undefined" and \
                instructions[j + 2].name.startswith("if_false") and \
                instructions[j + 3].name == "drop":
            target_idx = by_offset.get(instructions[j + 2].operands[0], hi)
            _process(frame, instructions, j + 4, target_idx, indent, loops)
            pending_default = frame.pop().text
            j = target_idx
            continue
        if ins.name == "dup" and j + 3 < hi and \
                instructions[j + 1].name == "is_undefined" and \
                instructions[j + 2].name.startswith("if_true") and \
                instructions[j + 3].name in ("to_object", "for_of_start"):
            # element is a pattern with a default: dup; is_undefined;
            # if_true Ldef; <pattern>; goto Lnext; Ldef: drop;
            # <default>; goto <pattern>; Lnext:
            parsed = _pattern_default(frame, instructions, j, by_offset)
            if parsed is not None:
                pattern, default, next_idx, _skip = parsed
                names.append(f"{pattern} = {default}")
                filled = True
                pending_ref = None
                j = next_idx
                ref_lo = j
                continue
        if ins.name in ("to_object", "for_of_start") and element_open \
                and not filled:
            # nested pattern element: for_of_next; drop; <pattern>
            parsed = _parse_pattern(frame, instructions, j, by_offset)
            if parsed is not None:
                names.append(parsed[0])
                filled = True
                pending_ref = None
                j = parsed[1]
                ref_lo = j
                continue
        if ins.name == "array_from" and ins.operands and \
                ins.operands[0] == 0 and j + 2 < hi \
                and instructions[j + 1].name == "push_0" \
                and instructions[j + 2].name == "for_of_next":
            # rest marker; a bare [] as a member object ([[].x])
            # is array_from 0 without the push_0/for_of_next tail
            rest_next = True
        elif ins.name.startswith("put_") and element_open \
                and not filled:
            # a put_ inside the next element's reference segment
            # (before its for_of_next) is not the element store
            if ins.name in ("put_field", "put_array_el",
                            "put_private_field"):
                private = None
                if ins.name == "put_private_field" and j > 0 \
                        and instructions[j - 1].name.startswith(
                            "get_var_ref"):
                    private = frame.var_ref_name(
                        instructions[j - 1].operands[0])
                target = None
                if pending_ref is not None:
                    target = _member_target(
                        frame, instructions, pending_ref[0],
                        pending_ref[1], ins, private)
                target = target or "/* ? */"
            else:
                target = _put_target(frame, ins) or "/* ? */"
            text = f"...{target}" if rest_next else target
            if pending_default is not None:
                text += f" = {pending_default}"
            names.append(text)
            filled = True
            rest_next = False
            pending_default = None
            pending_ref = None
            ref_lo = j + 1
        j += 1
    if element_open and not filled:
        names.append("")
    return names, j



def _assign_destructure(frame, instructions, pat_idx, src_idx, hi,
                        indent, loops, statements, by_offset):
    """Recover an assignment destructuring pattern block.

    Layout: Lpat: dup; for_of_start/to_object; <pattern>; goto Lafter;
    Lsrc: <src>; goto Lpat; Lafter: ...
    src_idx is the source block start, or None when the entry goto
    was merged into a preceding jump and the source block simply
    follows the pattern's continuation goto.  Returns the next index
    to process, or None when this is not such a pattern.
    """
    pat_offset = instructions[pat_idx].offset
    if src_idx is None and not any(
            instructions[k].name.startswith("goto")
            and instructions[k].operands
            and instructions[k].operands[0] == pat_offset
            for k in range(pat_idx + 1, hi)):
        return None
    pattern_text = None
    if instructions[pat_idx + 1].name == "to_object":
        parsed = _parse_pattern(
            frame, instructions, pat_idx + 1, by_offset)
        if parsed is None:
            return None
        pattern_text, k = parsed
        names = [pattern_text]
    else:
        names, j = _array_pattern_names(
            frame, instructions, pat_idx + 2, hi, indent, loops,
            by_offset)
        k = j + 1  # past iterator_close
        if not names and j == pat_idx + 2:
            pattern_text = "[]"  # empty pattern still checks src
    if not names and pattern_text is None:
        return None
    while k < hi and instructions[k].name == "drop":
        k += 1
    if src_idx is None:
        # source block follows the pattern continuation goto
        if k >= hi or not instructions[k].name.startswith("goto"):
            return None
        src_idx = k + 1
    # source block ends in a goto back to the pattern; a conditional
    # source (ternary) has one such goto per branch, so extend past
    # conditional targets that land beyond the first branch end
    def goto_pat_from(start):
        for m in range(start, len(instructions)):
            if instructions[m].name.startswith("goto") and \
                    instructions[m].operands and \
                    instructions[m].operands[0] == pat_offset:
                return m
        return None

    src_end = goto_pat_from(src_idx)
    if src_end is None:
        return None
    changed = True
    while changed:
        changed = False
        for m in range(src_idx, src_end):
            ins = instructions[m]
            if ins.name.startswith(("if_false", "if_true")) and \
                    ins.operands:
                t_idx = by_offset.get(ins.operands[0])
                if t_idx is not None and t_idx > src_end:
                    nxt_end = goto_pat_from(t_idx)
                    if nxt_end is not None and nxt_end > src_end:
                        src_end = nxt_end
                        changed = True
    _process(frame, instructions, src_idx, src_end, indent, loops)
    src = frame.pop()
    if instructions[pat_idx + 1].name == "to_object":
        expr = f"({pattern_text} = {src.text})"
    else:
        expr = f"[{', '.join(names)}] = {src.text}"
    # continuation after the pattern body (past its drops) is a goto
    # to the code after the source block, or a return of the
    # assignment result still on the stack
    if k < hi and instructions[k].name.startswith("goto"):
        frame.stack.append(Expr(expr, 2))
        return by_offset.get(instructions[k].operands[0], hi)
    if k < hi and instructions[k].name in (
            "return", "return_async", "return_undef"):
        # emit here: linear flow after the return would fall into
        # the source block that follows it
        if instructions[k].name == "return_undef":
            statements.append(expr + ";")
            statements.append("return;")
        else:
            statements.append(f"return {expr};")
        return src_end + 1
    statements.append(expr + ";")
    nxt_i = src_end + 1
    if nxt_i < hi and instructions[nxt_i].name == "drop":
        nxt_i += 1  # assignment result discarded
    return nxt_i


def _process(frame, instructions, lo, hi, indent, loops):
    """Process instructions[lo:hi], return statement lines (unindented
    relative to indent; caller adds padding for block contents)."""
    statements: list[str] = []
    by_offset = {ins.offset: idx for idx, ins in enumerate(instructions)}
    # loop heads: targets of backward gotos inside this range
    loop_heads = {}
    for idx in range(lo, hi):
        ins = instructions[idx]
        if _is_jump(ins.name) and ins.operands:
            target = ins.operands[0]
            if target < ins.offset and target in by_offset:
                loop_heads.setdefault(by_offset[target], []).append(idx)

    i = lo
    while i < hi:
        if i in frame.skip_indices:
            if instructions[i].name == "rest":
                frame.stack.append(Expr(
                    frame.arg_name(instructions[i].operands[0])))
            i += 1
            continue
        ins = instructions[i]

        # with: <obj>; set_loc_uninitialized <with>; to_object;
        # set_loc/put_loc <with>; body.  The set_ form leaves the
        # scope object on the stack for the body's first chain.
        if ins.name == "set_loc_uninitialized" and i + 2 < hi \
                and frame.loc_name(ins.operands[0]) == "<with>" \
                and instructions[i + 1].name == "to_object" \
                and instructions[i + 2].name.startswith(
                    ("set_loc", "put_loc")) \
                and instructions[i + 2].operands[0] == ins.operands[0]:
            obj = frame.pop()
            placeholder = None
            if instructions[i + 2].name.startswith("set_loc"):
                placeholder = Expr("<with>")
                frame.stack.append(placeholder)
            end = _with_body_end(frame, instructions, i + 3, hi,
                                 ins.operands[0], by_offset)
            body = _process(frame, instructions, i + 3, end, indent,
                            loops)
            if placeholder is not None and placeholder in frame.stack:
                frame.stack.remove(placeholder)
            statements.append(f"with ({obj.text}) {{")
            statements.extend("  " + b for b in body)
            statements.append("}")
            i = end
            continue

        # for-of / for-in: <src>; for_of_start; goto Lnext;
        # put_loc var; body; Lnext: for_of_next; if_false Lbody; drop...
        if ins.name in ("for_of_start", "for_in_start", "for_await_of_start") and i + 2 < hi \
                and instructions[i + 1].name.startswith("goto"):
            next_idx = by_offset.get(instructions[i + 1].operands[0], hi)
            put_ins = instructions[i + 2]
            var_name = _put_target(frame, put_ins)
            src = frame.pop()
            body_lo = i + 3
            member_target = None
            if var_name is None and put_ins.name not in (
                    "for_of_start", "to_object", "using_check"):
                # member target: <obj expr>; swap; put_field 'x'
                #   for (a.x in ...) / for (o.a.b of ...)
                # <obj expr>; <key expr>; rot3l; put_array_el
                #   for (a[0] in ...) / for (o[k] of ...)
                # <obj expr>; swap; get_var_ref #x; put_private_field
                # The iterated value sits under the reference expr, so
                # replay the reference instructions on a fresh stack.
                j = i + 2
                while j < next_idx:
                    nm = instructions[j].name
                    nxt_nm = instructions[j + 1].name \
                        if j + 1 < next_idx else ""
                    if nm == "swap" and nxt_nm == "put_field":
                        want, end = 1, j + 2
                        break
                    if nm == "rot3l" and nxt_nm == "put_array_el":
                        want, end = 2, j + 2
                        break
                    if nm == "swap" and nxt_nm.startswith("get_var_ref") \
                            and j + 2 < next_idx and \
                            instructions[j + 2].name == "put_private_field":
                        want, end = 1, j + 3
                        break
                    if nm.startswith(("goto", "if_", "put_", "set_",
                                      "drop", "return", "throw", "catch")):
                        j = next_idx
                        break
                    j += 1
                if j < next_idx:
                    saved_stack = frame.stack
                    frame.stack = []
                    dummy: list[str] = []
                    k = i + 2
                    while k < j:
                        k = _exec_one(frame, instructions, k, indent,
                                      dummy)
                    ref = frame.stack
                    frame.stack = saved_stack
                    if not dummy and len(ref) == want and all(
                            "stack underflow" not in e.text for e in ref):
                        if want == 2:
                            member_target = \
                                f"{ref[0].wrap(18)}[{ref[1].text}]"
                        elif instructions[j + 1].name == "put_field":
                            field = str(instructions[j + 1].operands[0])
                            member_target = f"{ref[0].wrap(18)}.{field}" \
                                if IDENT.match(field) else \
                                f"{ref[0].wrap(18)}[{json.dumps(field)}]"
                        else:
                            priv = frame.var_ref_name(
                                instructions[j + 1].operands[0])
                            member_target = f"{ref[0].wrap(18)}.{priv}"
                        body_lo = end
            if put_ins.name == "for_of_start":
                # array destructuring: for_of_next; drop; put_loc x; ...
                names = []
                j = i + 3
                while j < next_idx and instructions[j].name != "iterator_close":
                    if instructions[j].name.startswith("put_loc"):
                        names.append(_put_target(frame, instructions[j]))
                    j += 1
                var_name = "[" + ", ".join(names) + "]"
                body_lo = j + 1
            elif put_ins.name == "to_object":
                # object destructuring: get_field2 'x'; put_loc x; ...; drop
                names = []
                j = i + 3
                while j < next_idx and instructions[j].name.startswith(
                        ("get_field", "put_loc")):
                    if instructions[j].name.startswith("get_field"):
                        names.append(str(instructions[j].operands[0]))
                    j += 1
                if j < next_idx and instructions[j].name == "drop":
                    j += 1
                var_name = "{" + ", ".join(names) + "}"
                body_lo = j
            using_kind = None
            if put_ins.name == "using_check" and i + 4 < hi and \
                    instructions[i + 3].name.startswith("put_loc") and \
                    instructions[i + 4].name.startswith("put_loc"):
                # for (using x of ...): using_check; put_loc
                # <using_dispose>; put_loc x; catch Lh; body; dispose
                using_kind = "await using" if put_ins.operands and \
                    put_ins.operands[0] == 1 else "using"
                var_name = frame.loc_name(instructions[i + 4].operands[0])
                frame.local_declared.add(
                    ("loc", instructions[i + 4].operands[0]))
                body_lo = i + 5
            # break jumps to the iterator-close entry, just past the
            # done-value drop after the next/if_false sequence:
            #   for-of:  for_of_next; if_false Lbody; drop; iterator_close
            #   for-in:  for_in_next; if_false Lbody; drop; drop
            #   await:   dup3; drop; call_method; await;
            #            iterator_get_value_done; if_false Lbody; drop;
            #            drop; drop; dup; is_undefined; if_true Lend; ...
            # continue jumps to the next sequence itself.
            end_offset = -1
            for k in range(next_idx, min(next_idx + 8, hi)):
                if instructions[k].name.startswith("if_false"):
                    if k + 2 < hi and instructions[k + 1].name == "drop":
                        end_offset = instructions[k + 2].offset
                    break
            body = _process(frame, instructions, body_lo, next_idx, indent,
                            loops + [{"head": instructions[i + 2].offset,
                                      "end": end_offset,
                                      "continue":
                                          instructions[next_idx].offset
                                          if next_idx < hi else -1}])
            kind = using_kind or "const"
            if using_kind is None and member_target is None and \
                    put_ins.operands and \
                    isinstance(put_ins.operands[0], int):
                kind = frame.loc_kind(put_ins.operands[0])
            op = "of" if ins.name != "for_in_start" else "in"
            await_kw = "await " if ins.name == "for_await_of_start" else ""
            if member_target:
                statements.append(
                    f"for {await_kw}({member_target} {op} {src.text}) {{")
            else:
                statements.append(
                    f"for {await_kw}({kind} {var_name} {op} {src.text}) {{")
            statements.extend("  " + b for b in body)
            statements.append("}")
            # skip for_of_next, if_false, drop(s), iterator_close
            j = next_idx
            if ins.name == "for_await_of_start":
                while j < hi and instructions[j].name in (
                        "dup3", "drop", "call_method", "await",
                        "iterator_get_value_done") or (
                        j < hi and instructions[j].name.startswith("if_false")):
                    j += 1
                if j + 2 < hi and instructions[j].name == "dup" and \
                        instructions[j + 1].name == "is_undefined" and \
                        instructions[j + 2].name.startswith("if_true"):
                    # close sequence ends at a drop of the iterator
                    # itself; consume it too or it underflows
                    j = by_offset.get(instructions[j + 2].operands[0], hi)
                    if j < hi and instructions[j].name == "drop":
                        j += 1
            else:
                while j < hi and instructions[j].name in (
                        "for_of_next", "for_in_next", "drop", "iterator_close") \
                        or (j < hi and instructions[j].name.startswith("if_false")):
                    j += 1
            i = j
            continue

        # assignment destructuring via goto: goto Lsrc; Lpat: dup;
        # for_of_start/to_object; ...; Lsrc: src; goto Lpat
        if ins.name.startswith("goto") and i + 2 < hi and \
                instructions[i + 1].name == "dup" and \
                instructions[i + 2].name in ("to_object", "for_of_start"):
            src_idx = by_offset.get(ins.operands[0], hi)
            if src_idx < hi:
                nxt_i = _assign_destructure(
                    frame, instructions, i + 1, src_idx, hi, indent,
                    loops, statements, by_offset)
                if nxt_i is not None:
                    i = nxt_i
                    continue

        # bare assignment-destructuring pattern: the entry goto was
        # merged into a preceding jump (else branch, loop exit,
        # ternary branch), so flow resumes at the pattern itself;
        # the source block still follows the pattern and jumps back
        if ins.name == "dup" and i + 1 < hi and \
                instructions[i + 1].name in ("to_object", "for_of_start"):
            nxt_i = _assign_destructure(
                frame, instructions, i, None, hi, indent, loops,
                statements, by_offset)
            if nxt_i is not None:
                i = nxt_i
                continue

        # assignment destructuring: src; for_of_start; for_of_next; drop;
        # put x; ...; iterator_close
        if ins.name == "for_of_start" and i + 1 < hi and \
                instructions[i + 1].name == "for_of_next":
            names, j = _array_pattern_names(
                frame, instructions, i + 1, hi, indent, loops, by_offset)
            if names and j < hi:
                src = frame.pop()
                statements.append(
                    f"[{', '.join(names)}] = {src.text};")
                i = j + 1
                if i < hi and instructions[i].name == "drop":
                    i += 1
                continue

        # module function hoisting guard: push_this; if_false L; ...
        if ins.name == "push_this" and i + 1 < hi \
                and instructions[i + 1].name.startswith("if_false"):
            i += 2
            continue

        # optional chaining: dup; is_undefined_or_null; if_false L1;
        # drop; undefined; goto L2; L1: <member access>; L2:
        if (
            ins.name == "dup" and i + 5 < hi
            and instructions[i + 1].name == "is_undefined_or_null"
            and instructions[i + 2].name.startswith("if_false")
            and instructions[i + 3].name == "drop"
            and instructions[i + 4].name == "undefined"
            and instructions[i + 5].name.startswith("goto")
        ):
            member_idx = by_offset.get(instructions[i + 2].operands[0], hi)
            end_idx = by_offset.get(instructions[i + 5].operands[0], hi)
            obj = frame.stack[-1] if frame.stack else Expr("/* ? */")
            # delete a?.b.c: member branch ends goto past the null
            # branch's drop; push_true.  (a?.b)(): member branch
            # (get_field2) ends goto past the null branch's extra
            # undefined (the this slot for the following call_method)
            member_end, join_idx, chain_kind = end_idx, end_idx, None
            if member_idx < end_idx and \
                    instructions[end_idx - 1].name.startswith("goto"):
                target = by_offset.get(
                    instructions[end_idx - 1].operands[0], hi)
                if target == end_idx + 2 and end_idx + 1 < hi and \
                        instructions[end_idx].name == "drop" and \
                        instructions[end_idx + 1].name == "push_true":
                    member_end, join_idx, chain_kind = \
                        end_idx - 1, target, "delete"
                elif target == end_idx + 1 and end_idx < hi and \
                        instructions[end_idx].name == "undefined":
                    member_end, join_idx, chain_kind = \
                        end_idx - 1, target, "call"
            _process(frame, instructions, member_idx, member_end,
                     indent, loops)
            result = frame.pop()
            text = result.text
            if text.startswith(obj.text + "."):
                text = obj.text + "?." + text[len(obj.text) + 1:]
            elif text.startswith(obj.text + "["):
                text = obj.text + "?." + text[len(obj.text):]
            elif text.startswith("delete " + obj.text + "."):
                text = "delete " + obj.text + "?." + \
                    text[len("delete " + obj.text) + 1:]
            elif text.startswith("delete " + obj.text + "["):
                text = "delete " + obj.text + "?." + \
                    text[len("delete " + obj.text):]
            else:
                text = f"{obj.text}?.({text})"
            if chain_kind == "call":
                frame.pop()  # this slot left by get_field2
                frame.stack.append(Expr("undefined"))
                frame.stack.append(Expr(f"({text})", 18))
            else:
                frame.stack.append(Expr(text, 18))
            i = join_idx
            continue

        # destructuring: undefined; dup; is_undefined; if_true Ldef; ...
        if (
            ins.name == "undefined" and i + 3 < hi
            and instructions[i + 1].name == "dup"
            and instructions[i + 2].name == "is_undefined"
            and instructions[i + 3].name.startswith("if_true")
        ):
            nxt_i = _process_destructure(frame, instructions, i, hi, indent,
                                         loops, statements, by_offset)
            if nxt_i is not None:
                i = nxt_i
                continue

        if i in loop_heads:
            i = _process_loop(frame, instructions, i, loop_heads[i], hi,
                              indent, loops, statements, by_offset)
            continue

        # switch: dup; case; strict_eq; if_false/if_true ...
        if ins.name == "dup":
            eq = None
            for k in range(i + 1, min(i + 5, hi)):
                if instructions[k].name == "strict_eq":
                    eq = k
                    break
            if eq is not None and eq + 1 < hi and instructions[eq + 1].name.startswith(
                    ("if_false", "if_true")):
                nxt_i = _process_switch(frame, instructions, i, hi, indent,
                                        loops, statements, by_offset)
                if nxt_i is not None:
                    i = nxt_i
                    continue

        # static fields initializer: dup; fclosure <init>;
        # set_home_object; call_method 0; drop, class on stack top.
        # The init body is this.x = <expr>; per static field.
        if ins.name == "dup" and i + 4 < hi and \
                instructions[i + 1].name in ("fclosure", "fclosure8") and \
                instructions[i + 2].name == "set_home_object" and \
                instructions[i + 3].name == "call_method" and \
                instructions[i + 3].operands[0] == 0 and \
                instructions[i + 4].name == "drop" and \
                frame.stack and frame.stack[-1].text.startswith("class ") \
                and frame.stack[-1].props is not None:
            cls = frame.stack[-1]
            cpool = frame.func.cpool
            init = cpool[instructions[i + 1].operands[0]] \
                if instructions[i + 1].operands[0] < len(cpool) else None
            if init is not None and hasattr(init, "bytecode"):
                body = _function_source(init, frame.resolve_atom, 0)
                lines = [b.strip() for b in body
                         if b.strip() not in ('"use strict";', "this;")]
                if lines and all(t.startswith(("this.", "this["))
                                 for t in lines):
                    for t in lines:
                        field = t[5:] if t.startswith("this.") else t[4:]
                        cls.props.insert(len(cls.props) - 1,
                                         "static " + field)
                    _refresh_class_text(frame, cls)
                    i += 5
                    continue

        # class fields initializer call inside constructor: skip it
        # (but a captured <with>/<var> scope get starts a chain)
        if ins.name.startswith("get_var_ref") and \
                frame.var_ref_name(ins.operands[0]).startswith("<") and \
                not (i + 1 < hi
                     and instructions[i + 1].name.startswith("with_")):
            j = i
            while j < hi and instructions[j].name != "drop":
                j += 1
            i = j + 1
            continue

        if ins.name == "catch":
            nxt_i = _process_using_catch(frame, instructions, i, hi,
                                         indent, loops, statements,
                                         by_offset)
            if nxt_i is not None:
                i = nxt_i
                continue
            i = _process_try(frame, instructions, i, hi, indent, loops,
                             statements, by_offset)
            continue

        # yield: expr; yield; if_false L; [await;] [nip_catch; gosub F;]
        # return_async; L: drop|put...  (the nip_catch/gosub pair runs
        # the finally clause when the generator is closed at the yield)
        if ins.name == "yield":
            value = frame.pop()
            # async generator: expr; await; yield -- the await is
            # compiler-inserted (yielded value is awaited first);
            # a source-level `yield await x` has a second await
            if value.text.startswith("await "):
                value = Expr(value.text[6:])
            i += 1
            guard_end = None
            if i < hi and instructions[i].name.startswith("if_false"):
                k = i + 1
                while k < hi and instructions[k].name in (
                        "await", "nip_catch", "gosub"):
                    k += 1
                if k < hi and instructions[k].name == "return_async":
                    guard_end = by_offset.get(
                        instructions[i].operands[0], hi)
            if guard_end is not None:
                if guard_end < hi and \
                        instructions[guard_end].name == "drop":
                    statements.append(f"yield {value.text};")
                    i = guard_end + 1
                else:
                    frame.stack.append(Expr(f"yield {value.text}", 2))
                    i = guard_end
            else:
                frame.stack.append(Expr(f"yield {value.text}", 2))
            continue

        # yield*: src; for_of_start/for_await_of_start; drop; ...
        # iterator_next loop (async form awaits each next() result)
        if ins.name in ("for_of_start", "for_await_of_start") \
                and i + 3 < hi and \
                instructions[i + 1].name == "drop" and \
                any(instructions[k].name in ("yield_star", "async_yield_star")
                    for k in range(i, min(hi, i + 12))):
            src = frame.pop()
            yield_star_text = f"yield* {src.text}"
            # done-exit is the if_true target after iterator_next:
            # Ldone: get_field value; nip*3; <drop|put|return...>
            # (a get_field value;nip*3 also occurs on the inner
            # return path, so anchor on the jump, not the sequence)
            j = None
            for k in range(i + 2, min(hi, i + 12)):
                if instructions[k].name.startswith("if_true"):
                    cand = by_offset.get(instructions[k].operands[0], hi)
                    if cand + 3 < hi and \
                            instructions[cand].name == "get_field" and \
                            str(instructions[cand].operands[0]) == "value" and \
                            instructions[cand + 1].name == "nip" and \
                            instructions[cand + 2].name == "nip" and \
                            instructions[cand + 3].name == "nip":
                        j = cand + 4
                    break
            if j is None:
                # fallback: first get_field value; nip*3; drop
                j = i
                while j + 4 < hi:
                    if instructions[j].name == "get_field" and \
                            str(instructions[j].operands[0]) == "value" and \
                            instructions[j + 1].name == "nip" and \
                            instructions[j + 2].name == "nip" and \
                            instructions[j + 3].name == "nip" and \
                            instructions[j + 4].name == "drop":
                        j += 4
                        break
                    j += 1
            frame.stack.append(Expr(yield_star_text, 2))
            i = j
            continue

        # short-circuit: dup; if_false/if_true L; drop; rhs; L:
        if (
            ins.name == "dup" and i + 2 < hi
            and instructions[i + 1].name.startswith(("if_false", "if_true"))
            and instructions[i + 2].name == "drop"
        ):
            jump = instructions[i + 1]
            target_idx = by_offset.get(jump.operands[0], hi)
            lhs = frame.pop()
            rhs_statements = _process(frame, instructions, i + 3, target_idx,
                                      indent, loops)
            rhs = frame.pop()
            op = "&&" if jump.name.startswith("if_false") else "||"
            prec = 5 if op == "&&" else 4
            frame.stack.append(Expr(
                f"{lhs.wrap(prec)} {op} {rhs.wrap(prec + 1)}", prec))
            statements.extend(rhs_statements)
            i = target_idx
            continue

        if ins.name.startswith(("if_false", "if_true")):
            i = _process_conditional(frame, instructions, i, hi, indent,
                                     loops, statements, by_offset)
            continue

        if ins.name.startswith("goto"):
            target = ins.operands[0]
            if loops and target == loops[-1]["end"]:
                statements.append("break;")
            elif loops and target in (loops[-1]["head"], loops[-1].get("continue")):
                statements.append("continue;")
            elif target >= (instructions[hi].offset if hi < len(instructions) else 1 << 30):
                return statements
            elif by_offset.get(target, -1) > i:
                # forward jump in linear flow: label break, using/try
                # exit -- the skipped block is dead, follow the jump
                i = by_offset[target]
                continue
            else:
                statements.append(f"/* goto {target:04x} */")
            i += 1
            continue

        i = _exec_one(frame, instructions, i, indent, statements)
    return statements




def _process_switch(frame, instructions, i, hi, indent, loops,
                    statements, by_offset):
    """dup; case; strict_eq; if_false/if_true ...; body; goto end; ...

    Two passes: first collect the case segments and locate the switch
    end, then process bodies.  A switch at the end of a function has
    no subject drop: break compiles to return_undef and the end is a
    bare return_undef, which a conditional inside a case body may
    jump to directly (that jump is a break, not an else branch).
    """
    subject = frame.stack[-1] if frame.stack else Expr("/* switch */")
    base_stack = list(frame.stack)
    # segment: [value ranges or None for default, body_lo, body_hi,
    #           trailing goto target offset or None]
    segments = []
    end_idx = None      # confirmed switch end (subject drop / return)
    end_offset = None
    resume = None
    last_jump_offset = None
    p = i
    while p < hi:
        ins = instructions[p]
        if ins.name == "dup":
            ranges = []
            body_lo = None
            next_p = None
            q = p
            while q < hi and instructions[q].name == "dup":
                eq_idx = q + 1
                while eq_idx < hi and instructions[eq_idx].name != "strict_eq":
                    eq_idx += 1
                if eq_idx + 1 >= hi:
                    return None
                ranges.append((q + 1, eq_idx))
                jump = instructions[eq_idx + 1]
                if jump.name.startswith("if_true"):
                    body_lo = by_offset.get(jump.operands[0], hi)
                    q = eq_idx + 2
                    continue
                if jump.name.startswith("if_false"):
                    body_lo = eq_idx + 2
                    next_p = by_offset.get(jump.operands[0], hi)
                    last_jump_offset = jump.operands[0]
                    break
                return None
            if next_p is None:
                return None
            body_hi = next_p
            trailing_goto = None
            if body_hi > body_lo and \
                    instructions[body_hi - 1].name.startswith("goto"):
                trailing_goto = instructions[body_hi - 1].operands[0]
                cand = by_offset.get(trailing_goto)
                # switch end is the subject drop (or tail return);
                # a goto past hi may instead be a loop continue
                # landing on the increment, so do not infer the end
                # from cand >= hi alone, and never overwrite a
                # confirmed end with a later case's jump
                if cand is not None and cand >= next_p and \
                        instructions[cand].name in ("drop", "return_undef") \
                        and (end_idx is None or cand == end_idx):
                    end_idx, end_offset = cand, trailing_goto
                body_hi -= 1
            segments.append([ranges, body_lo, body_hi, trailing_goto])
            p = next_p
            if end_idx is not None and p >= end_idx:
                break
            continue
        if ins.name == "drop":
            end_idx, end_offset, resume = p, ins.offset, p + 1
            break
        if ins.name == "return_undef" and segments:
            # tail switch with no default (a default: return; compiles
            # to the same shape and needs no default to round-trip)
            end_idx, end_offset, resume = p, ins.offset, p
            break
        # default body until switch end
        body_hi = end_idx if end_idx is not None else hi
        trailing_goto = None
        if body_hi > p and instructions[body_hi - 1].name.startswith("goto"):
            trailing_goto = instructions[body_hi - 1].operands[0]
            body_hi -= 1
        if p < body_hi or trailing_goto is not None:
            segments.append([None, p, body_hi, trailing_goto])
        p = body_hi
        break
    if not segments:
        return None
    if resume is None:
        if end_idx is not None:
            resume = end_idx + 1 if end_idx < len(instructions) and \
                instructions[end_idx].name == "drop" else end_idx
        else:
            resume = hi
            if segments[-1][0] is not None:
                end_offset = last_jump_offset
            elif hi < len(instructions):
                end_offset = instructions[hi].offset
    if end_offset is None and hi > i and \
            instructions[hi - 1].name == "return_undef":
        end_offset = instructions[hi - 1].offset
    # break-as-return only when the switch end itself returns
    tail_return = end_idx is not None and end_idx < len(instructions) and \
        instructions[end_idx].name == "return_undef"
    if end_idx is None and resume >= len(instructions):
        tail_return = True
    body_starts = {instructions[s[1]].offset for s in segments
                   if s[1] < len(instructions)}
    cases = []
    for idx, (ranges, body_lo, body_hi, trailing_goto) in enumerate(segments):
        values = None
        if ranges is not None:
            values = []
            for lo, eq_idx in ranges:
                frame.stack = list(base_stack)
                _process(frame, instructions, lo, eq_idx, indent, loops)
                values.append(frame.pop().text)
        if tail_return and body_hi > body_lo and \
                instructions[body_hi - 1].name == "return_undef":
            body_hi -= 1
        frame.stack = list(base_stack)
        body = _process(frame, instructions, body_lo, body_hi, indent,
                        loops + [{"head": -1, "end": -2, "continue": -1,
                                  "switch_end": end_offset}])
        body = [b for b in body if b.strip() != f"{subject.text};"]
        if tail_return and body and body[-1].strip() == "return;":
            body.pop()
        terminator = "break;"
        if body and body[-1].strip().startswith(("return", "throw")):
            terminator = None
        elif trailing_goto is not None and trailing_goto in body_starts \
                and trailing_goto != end_offset:
            terminator = None  # fallthrough into the next case body
        elif trailing_goto is None and idx + 1 < len(segments) and \
                segments[idx + 1][0] is None and \
                body_hi >= segments[idx + 1][1]:
            terminator = None  # fallthrough into the default body
        elif trailing_goto is not None and loops and \
                trailing_goto != end_offset:
            # case ends in a loop continue: goto the loop head, the
            # continue target, or the increment tail that jumps back
            # to the head (for-loop continue inside a switch)
            tgt = by_offset.get(trailing_goto)
            if trailing_goto in (loops[-1]["head"],
                                 loops[-1].get("continue")):
                terminator = "continue;"
            elif tgt is not None and trailing_goto != loops[-1]["end"] \
                    and any(instructions[k].name.startswith("goto")
                            and instructions[k].operands
                            and instructions[k].operands[0]
                            == loops[-1]["head"]
                            for k in range(tgt, min(tgt + 7,
                                                    len(instructions)))):
                terminator = "continue;"
        cases.append((values, body, terminator))
    frame.stack = list(base_stack)
    frame.pop()  # subject
    statements.append(f"switch ({subject.text}) {{")
    for values, body, terminator in cases:
        if values is None:
            statements.append("  default:")
        else:
            for value in values:
                statements.append(f"  case {value}:")
        statements.extend("    " + b for b in body)
        if terminator:
            statements.append("    " + terminator)
    statements.append("}")
    return resume


def _process_destructure(frame, instructions, i, hi, indent, loops,
                         statements, by_offset):
    default_idx = by_offset.get(instructions[i + 3].operands[0], hi)
    body_lo = i + 4
    if body_lo >= hi:
        return None
    names = []
    is_array = instructions[body_lo].name == "for_of_start"
    j = body_lo + 1
    end_idx = None
    seen_close = False
    rest_next = False
    while j < hi:
        ins = instructions[j]
        if ins.name == "iterator_close":
            seen_close = True
        if ins.name == "array_from" and ins.operands and ins.operands[0] == 0:
            rest_next = True
        if ins.name.startswith("goto") and (seen_close or not is_array):
            end_idx = by_offset.get(ins.operands[0], hi)
            break
        if ins.name.startswith("put_"):
            target = _put_target(frame, ins)
            names.append(f"...{target}" if rest_next else target)
            rest_next = False
        j += 1
    if end_idx is None or not names:
        return None
    # source expression lives in the default branch: drop; <src>; goto body
    src_lo = default_idx + 1  # skip drop
    src_hi = src_lo
    while src_hi < hi and not instructions[src_hi].name.startswith("goto"):
        src_hi += 1
    _process(frame, instructions, src_lo, src_hi, indent, loops)
    src = frame.pop()
    kind = frame.declared.get(names[0], "const")
    if is_array:
        pattern = "[" + ", ".join(names) + "]"
    else:
        pattern = "{" + ", ".join(names) + "}"
    statements.append(f"{kind} {pattern} = {src.text};")
    for n in names:
        frame.local_declared.add(n.lstrip("."))
    return end_idx


def _process_using_catch(frame, instructions, i, hi, indent, loops,
                         statements, by_offset):
    """Recognise a `using` / `await using` scope, compiled as:

        catch Lh; <decls and body>; drop; using_dispose_init;
        [catch Lm;] using_dispose[_async] x; ...; using_dispose_end;
        goto Lafter / return; Lh: using_dispose[_async] x; ...; throw;
        Lafter:

    The declaration itself is emitted by the using_check handler.
    Returns the next index to process, or None if not this shape.
    """
    handler_idx = by_offset.get(instructions[i].operands[0], hi)
    if handler_idx <= i or handler_idx >= hi:
        return None
    # handler must be only dispose machinery ending in throw
    j = handler_idx
    saw_dispose = False
    saw_throw = False
    while j < hi and instructions[j].name in (
            "using_dispose", "using_dispose_async", "catch", "await",
            "drop", "using_dispose_merge", "throw"):
        saw_dispose |= instructions[j].name.startswith("using_dispose")
        saw_throw |= instructions[j].name == "throw"
        j += 1
    if not (saw_dispose and saw_throw):
        return None
    handler_end = j
    # last dispose_init in the body whose dispose_end is followed only
    # by a continuation stub (goto/return) up to the handler
    dispose_init = None
    dispose_end = None
    for k in range(i + 1, handler_idx):
        if instructions[k].name != "using_dispose_init":
            continue
        end = k + 1
        while end < handler_idx and \
                instructions[end].name != "using_dispose_end":
            end += 1
        if end >= handler_idx:
            continue
        tail = instructions[end + 1:handler_idx]
        if all(t.name.startswith("goto") or t.name in (
                "return", "return_undef", "return_async", "drop",
                "undefined") for t in tail):
            dispose_init, dispose_end = k, end
    if dispose_init is not None:
        body_hi = dispose_init
        if body_hi > i + 1 and instructions[body_hi - 1].name in (
                "drop", "nip_catch"):
            body_hi -= 1  # catch slot
        body = _process(frame, instructions, i + 1, body_hi, indent, loops)
        statements.extend(body)
        frame.skip_indices.update(range(handler_idx, handler_end))
        return dispose_end + 1
    # body ends in throw: no dispose_init on the normal path, but the
    # handler still disposes. Only claim it if a using decl is inside.
    if any(instructions[k].name == "using_check"
           for k in range(i + 1, handler_idx)):
        body = _process(frame, instructions, i + 1, handler_idx,
                        indent, loops)
        statements.extend(body)
        frame.skip_indices.update(range(handler_idx, handler_end))
        return handler_end
    return None


def _process_try(frame, instructions, i, hi, indent, loops, statements,
                 by_offset):
    catch_idx = by_offset.get(instructions[i].operands[0], hi)
    # find matching nip_catch (account for nested try)
    depth = 0
    nip_idx = None
    for idx in range(i + 1, catch_idx):
        if instructions[idx].name == "catch":
            depth += 1
        elif instructions[idx].name == "nip_catch":
            # yield guard inside the body: yield; if_false L;
            # nip_catch; gosub F; return_async; L: ... -- that
            # nip_catch closes the catch for the generator-close
            # path only, it does not end the try body
            if idx >= 2 and instructions[idx - 2].name == "yield" and \
                    instructions[idx - 1].name.startswith("if_false"):
                continue
            # async generator form: yield; if_false L; await; nip_catch
            if idx >= 3 and instructions[idx - 3].name == "yield" and \
                    instructions[idx - 2].name.startswith("if_false") and \
                    instructions[idx - 1].name == "await":
                continue
            if depth == 0:
                nip_idx = idx
                break
            depth -= 1
    if nip_idx is None:
        # statement try: catch Lh; body; drop; goto Lend; Lh: ...
        body_hi = catch_idx
        end_idx = None
        # linear end of the whole try construct (after the handler /
        # finally subroutine); a trailing goto to a loop head or an
        # outer continue target is an abrupt completion, not the
        # resume point -- resuming there reprocesses the loop forever
        linear_end = None
        finally_target = None

        def _construct_end_idx():
            """Index just past the handler/finally subroutine."""
            fin = None
            guard_idx = None
            j = catch_idx
            if j < len(instructions) and instructions[j].name == "gosub":
                fin = instructions[j].operands[0]
            else:
                if j < len(instructions) and (
                        instructions[j].name.startswith("put_loc")
                        or instructions[j].name == "drop"):
                    j += 1
                if j < len(instructions) \
                        and instructions[j].name == "catch":
                    guard_idx = by_offset.get(
                        instructions[j].operands[0])
                    if guard_idx is not None \
                            and guard_idx < len(instructions) \
                            and instructions[guard_idx].name == "gosub":
                        fin = instructions[guard_idx].operands[0]
            if fin is not None:
                r = by_offset.get(fin)
                if r is None:
                    return None
                while r < len(instructions) \
                        and instructions[r].name != "ret":
                    r += 1
                return r + 1
            if guard_idx is not None:
                return guard_idx + 1
            return None

        def _is_tail_exit(target):
            """A goto to the loop head/continue target is the try's
            normal exit (not a continue) when the construct sits at
            the loop tail: what follows it is the increment, the
            next/condition evaluation, or the tail goto to the head.
            Keeping it would add a spurious continue; dropping a
            real continue there is equivalent, since normal
            completion reaches the same place."""
            if not loops:
                return False
            ctx = loops[-1]
            if target not in (ctx.get("head"), ctx.get("continue"),
                              ctx.get("switch_end")):
                return False
            end = _construct_end_idx()
            if end is None or end >= len(instructions):
                return False
            nxt = instructions[end]
            if nxt.offset in (ctx.get("continue"),
                              ctx.get("switch_end")):
                return True
            return nxt.name.startswith("goto") and bool(nxt.operands) \
                and nxt.operands[0] in (ctx.get("head"),
                                        ctx.get("continue"),
                                        ctx.get("switch_end"))

        # trailing artefacts before handler: drop/goto/undefined/gosub/drop
        k = body_hi
        if k > i + 1 and instructions[k - 1].name == "return_undef":
            k -= 1
        if k > i + 1 and instructions[k - 1].name.startswith("goto") \
                and _is_abrupt_target(loops,
                                      instructions[k - 1].operands[0]) \
                and not _is_tail_exit(instructions[k - 1].operands[0]):
            # body ends in break/continue (drop; undefined; gosub
            # finally; drop; goto loop end/head/continue): keep the
            # whole sequence in the body so the goto recovers as
            # break/continue, and resume after the handler instead
            # of at the goto target.  A normal exit to the same
            # target (try last in the loop body) recovers as an
            # explicit continue/break, which is equivalent.
            for m in range(max(i + 1, k - 5), k):
                if instructions[m].name == "gosub":
                    finally_target = instructions[m].operands[0]
        else:
            if k > i + 1 and instructions[k - 1].name.startswith("goto"):
                end_idx = by_offset.get(instructions[k - 1].operands[0], hi)
                k -= 1
            if k > i + 1 and instructions[k - 1].name == "drop":
                k -= 1  # catch slot
            if k > i + 1 and instructions[k - 1].name == "gosub":
                finally_target = instructions[k - 1].operands[0]
                k -= 1
                if k > i + 1 and instructions[k - 1].name == "undefined":
                    k -= 1
                if k > i + 1 and instructions[k - 1].name == "drop":
                    k -= 1
        try_stmts = _process(frame, instructions, i + 1, k, indent, loops)
        j = catch_idx
        catch_var = None
        catch_body = []
        has_catch = False
        if j < hi and instructions[j].name == "gosub":
            # finally only: Lh: gosub Lfin; throw; Lfin: body; ret; Lend:
            finally_target = instructions[j].operands[0]
        else:
            has_catch = True
            if j < hi and instructions[j].name.startswith("put_loc"):
                catch_var = frame.loc_name(instructions[j].operands[0])
                j += 1
            elif j < hi and instructions[j].name == "drop":
                j += 1
            if j < hi and instructions[j].name == "catch":
                guard = by_offset.get(instructions[j].operands[0], hi)
                ck = guard
                if ck > j + 1 and instructions[ck - 1].name.startswith("goto") \
                        and _is_abrupt_target(
                            loops, instructions[ck - 1].operands[0]) \
                        and not _is_tail_exit(
                            instructions[ck - 1].operands[0]):
                    # catch body ends in break/continue: keep the
                    # exit sequence (see the try-body case above)
                    for m in range(max(j + 1, ck - 5), ck):
                        if instructions[m].name == "gosub":
                            finally_target = instructions[m].operands[0]
                else:
                    if ck > j + 1 and instructions[ck - 1].name.startswith("goto"):
                        end_idx = by_offset.get(
                            instructions[ck - 1].operands[0], hi)
                        ck -= 1
                    if ck > j + 1 and instructions[ck - 1].name == "drop":
                        ck -= 1
                    if ck > j + 1 and instructions[ck - 1].name == "gosub":
                        finally_target = instructions[ck - 1].operands[0]
                        ck -= 1
                        if ck > j + 1 and instructions[ck - 1].name == "undefined":
                            ck -= 1
                catch_body = _process(frame, instructions, j + 1, ck,
                                      indent, loops)
                linear_end = guard + 1 if guard < hi else hi
                if finally_target is None and end_idx is None:
                    end_idx = linear_end
            else:
                catch_body = _process(
                    frame, instructions, j,
                    end_idx if end_idx is not None and end_idx > j else hi,
                    indent, loops)
        finally_stmts = []
        if finally_target is not None:
            fin_idx = by_offset.get(finally_target, hi)
            ret_idx = fin_idx
            while ret_idx < hi and instructions[ret_idx].name != "ret":
                ret_idx += 1
            finally_stmts = _process(frame, instructions, fin_idx, ret_idx,
                                     indent, loops)
            linear_end = ret_idx + 1
            if end_idx is None:
                end_idx = linear_end
        if end_idx is not None and end_idx <= i:
            end_idx = linear_end if linear_end is not None else hi
        if end_idx is None and linear_end is not None:
            end_idx = linear_end
        # abrupt-exit artefacts inside the body (drop catch slot;
        # undefined; gosub finally; drop; goto continue/break) and
        # the eval completion-value save/restore around the finally
        # subroutine leave placeholder lines, not source statements
        try_stmts = [s for s in try_stmts
                     if "stack underflow" not in s
                     and s.strip() not in ("undefined;", "<ret>;")]
        finally_stmts = [s for s in finally_stmts
                         if "stack underflow" not in s
                         and s.strip() not in ("undefined;", "<ret>;")]
        catch_body = [s for s in catch_body
                      if "stack underflow" not in s
                      and s.strip() not in ("undefined;", "return;",
                                            "<ret>;")]
        catch_body = [s for s in catch_body
                      if not s.strip().startswith("throw /*")]
        for k, stmt in enumerate(catch_body):
            if stmt.strip().startswith("return "):
                catch_body = catch_body[:k + 1] + [
                    s2 for s2 in catch_body[k + 1:]
                    if s2.strip() in ("}", "} else {")]
                break
        statements.append("try {")
        statements.extend("  " + s for s in try_stmts)
        if has_catch:
            if catch_var:
                statements.append(f"}} catch ({catch_var}) {{")
            else:
                statements.append("} catch {")
            statements.extend("  " + s for s in catch_body)
        if finally_stmts:
            statements.append("} finally {")
            statements.extend("  " + s for s in finally_stmts)
        statements.append("}")
        return end_idx if end_idx is not None else hi
    base = len(frame.stack)
    try_stmts = _process(frame, instructions, i + 1, nip_idx, indent, loops)
    try_stmts = [s for s in try_stmts if "stack underflow" not in s]
    if len(frame.stack) > base:
        value = frame.pop()
        if value.text != "/* stack underflow */":
            try_stmts.append(f"return {value.text};")
    # finally subroutine?
    finally_target = None
    after_nip = nip_idx + 1
    if after_nip < hi and instructions[after_nip].name == "gosub":
        finally_target = instructions[after_nip].operands[0]
    # catch clause; a handler of gosub Lfin; throw is finally-only
    # (return/break inside try/finally), not a catch clause
    j = catch_idx
    catch_var = None
    has_catch = not (j + 1 < hi and instructions[j].name == "gosub"
                     and instructions[j + 1].name == "throw")
    if not has_catch:
        finally_target = instructions[j].operands[0]
    if has_catch and j < hi and instructions[j].name.startswith("put_loc"):
        catch_var = frame.loc_name(instructions[j].operands[0])
        j += 1
    elif has_catch and j < hi and instructions[j].name == "drop":
        j += 1
    # optional rethrow guard: catch L; ... nip_catch; gosub; return; L: gosub; throw
    end_idx = hi
    catch_body = []
    if has_catch and j < hi and instructions[j].name == "catch":
        guard_target = by_offset.get(instructions[j].operands[0], hi)
        catch_body = _process(frame, instructions, j + 1, guard_target,
                              indent, loops)
        # strip trailing nip_catch/gosub/return artefacts
        catch_body = [s for s in catch_body
                      if "unsupported: nip_catch" not in s
                      and "unsupported: gosub" not in s]
        if len(frame.stack) > base:
            value = frame.pop()
            if value.text != "/* stack underflow */":
                catch_body.append(f"return {value.text};")
        # finally body lives at the gosub target inside the guard
        for idx in range(guard_target, hi):
            if instructions[idx].name == "gosub":
                finally_target = instructions[idx].operands[0]
                break
        end_idx = guard_target
        if finally_target is None and guard_target < hi \
                and instructions[guard_target].name == "throw":
            end_idx = guard_target + 1
    elif has_catch:
        # no finally: catch body runs to end of region or a goto target
        catch_body = _process(frame, instructions, j, hi, indent, loops)
        end_idx = hi
    finally_stmts = []
    if finally_target is not None:
        fin_idx = by_offset.get(finally_target, hi)
        ret_idx = fin_idx
        while ret_idx < hi and instructions[ret_idx].name != "ret":
            ret_idx += 1
        finally_stmts = _process(frame, instructions, fin_idx, ret_idx,
                                 indent, loops)
        end_idx = ret_idx + 1
    statements.append("try {")
    statements.extend("  " + s for s in try_stmts)
    if has_catch:
        if catch_var:
            statements.append(f"}} catch ({catch_var}) {{")
        else:
            statements.append("} catch {")
        statements.extend("  " + s for s in catch_body)
    if finally_stmts:
        statements.append("} finally {")
        statements.extend("  " + s for s in finally_stmts)
    statements.append("}")
    return end_idx


def _process_conditional(frame, instructions, i, hi, indent, loops,
                         statements, by_offset):
    ins = instructions[i]
    target = ins.operands[0]
    target_idx = by_offset.get(target, hi)
    cond = frame.pop()
    is_false_jump = ins.name.startswith("if_false")

    # if (cond) break/continue inside a loop (continue may jump
    # backward to the loop head)
    if loops and target in (loops[-1]["end"], loops[-1]["head"],
                            loops[-1].get("continue")):
        action = "break" if target == loops[-1]["end"] else "continue"
        text = cond.text if not is_false_jump else _negate(cond)
        statements.append(f"if ({text}) {action};")
        return i + 1

    # conditional jump straight to the switch end is a break
    if loops and target == loops[-1].get("switch_end"):
        text = cond.text if not is_false_jump else _negate(cond)
        statements.append(f"if ({text}) break;")
        return i + 1

    if target_idx <= i:
        statements.append(f"/* backward jump {ins.name} {target:04x} */")
        return i + 1

    # jump over an unconditional break/continue goto:
    # if_true L; goto Lend; L: ...  ==  if (!cond) break; ...
    # (labelled break / continue compiled through a nested loop
    # collapses to this shape)
    if loops and i + 1 < hi and instructions[i + 1].name.startswith("goto") \
            and instructions[i + 1].operands:
        g = instructions[i + 1].operands[0]
        if g in (loops[-1]["end"], loops[-1].get("switch_end")):
            action = "break"
        elif g in (loops[-1]["head"], loops[-1].get("continue")):
            action = "continue"
        else:
            action = None
        if action is not None and target_idx > i + 1:
            text = _negate(cond) if not is_false_jump else cond.text
            statements.append(f"if ({text}) {action};")
            return target_idx

    # if without else followed by assignment destructuring: the
    # compiler merges the destructuring entry goto into this jump,
    # so the pattern (dup; for_of_start/to_object) sits between the
    # then branch and the source block this jump targets:
    #   if_* Lsrc; <then>; goto Lsrc; Lpat: dup; for_of_start; ...;
    #   goto Lafter; Lsrc: <src>; goto Lpat; Lafter:
    # The pattern is not an else branch. Emit the if with the then
    # branch ending before the pattern, then resume at the goto
    # before the pattern so the goto-destructuring handler in
    # _process picks it up as a normal entry goto.
    for p in range(i + 2, target_idx - 1):
        if instructions[p].name == "dup" and \
                instructions[p + 1].name in ("for_of_start", "to_object") and \
                instructions[p - 1].name.startswith("goto") and \
                instructions[p - 1].operands \
                and instructions[p - 1].operands[0] == target:
            pat_offset = instructions[p].offset
            src_goto = any(
                instructions[k].name.startswith("goto")
                and instructions[k].operands
                and instructions[k].operands[0] == pat_offset
                for k in range(target_idx, hi))
            if not src_goto:
                continue
            base_stack = list(frame.stack)
            then_stmts = _process(frame, instructions, i + 1, p - 1,
                                  indent, loops)
            frame.stack = base_stack
            cond_text = cond.text if is_false_jump else _negate(cond)
            statements.append(f"if ({cond_text}) {{")
            statements.extend("  " + s for s in then_stmts)
            statements.append("}")
            return p - 1

    # else branch is (or starts with) an assignment destructuring,
    # or a ternary branch is one: the conditional jump targets the
    # destructuring source block, and the pattern sits between the
    # then branch's join goto and that source block:
    #   if_* Lsrc; <then>; goto Ljoin; Lpat: dup; for_of_start; ...;
    #   goto Lafter; Lsrc: <src>; goto Lpat; Lafter: ...; Ljoin:
    # The else content is the pattern block through the join, not
    # the source block alone.  When both branches leave one value
    # and no statements it is a ternary whose else branch is the
    # destructuring assignment.
    for p in range(i + 1, target_idx - 1):
        if instructions[p].name != "dup" or \
                instructions[p + 1].name not in (
                    "for_of_start", "to_object"):
            continue
        if instructions[p - 1].name in (
                "return", "return_async", "return_undef", "throw") or \
                (instructions[p - 1].name.startswith("goto")
                 and instructions[p - 1].operands
                 and _is_abrupt_target(
                     loops, instructions[p - 1].operands[0])):
            # then branch ends abruptly (break/continue/return), so
            # there is no join goto before the pattern; code after
            # the conditional is only reachable through the else
            # branch, which therefore runs to the end of this block
            join_offset = None
            join_idx = hi
            then_hi = p  # include the abrupt terminator itself
        elif instructions[p - 1].name.startswith("goto") and \
                instructions[p - 1].operands:
            prev_offset = instructions[p - 1].operands[0]
            if prev_offset > target:
                join_offset = prev_offset
            else:
                # then branch is itself a destructuring assignment:
                # the instruction before this pattern is its source
                # block's goto back to the then pattern, and the
                # join is this pattern's continuation goto target
                prev_idx = by_offset.get(prev_offset)
                if prev_idx is None or prev_idx + 1 >= p or \
                        instructions[prev_idx].name != "dup" or \
                        instructions[prev_idx + 1].name not in (
                            "for_of_start", "to_object"):
                    continue
                join_offset = None
                for k in range(p + 1, target_idx):
                    if instructions[k].name.startswith("goto") and \
                            instructions[k].operands and \
                            instructions[k].operands[0] > target:
                        join_offset = instructions[k].operands[0]
                        break
                if join_offset is None:
                    continue
            join_idx = by_offset.get(join_offset, hi)
            then_hi = p - 1
        else:
            continue
        if join_idx > hi or join_idx <= target_idx:
            continue
        pat_offset = instructions[p].offset
        if not any(instructions[k].name.startswith("goto")
                   and instructions[k].operands
                   and instructions[k].operands[0] == pat_offset
                   for k in range(target_idx, join_idx)):
            continue
        base_stack = list(frame.stack)
        then_stmts = _process(frame, instructions, i + 1, then_hi,
                              indent, loops)
        then_stack = list(frame.stack)
        frame.stack = list(base_stack)
        else_stmts = _process(frame, instructions, p, join_idx,
                              indent, loops)
        else_stack = list(frame.stack)
        if (not then_stmts and not else_stmts
                and len(then_stack) == len(base_stack) + 1
                and len(else_stack) == len(base_stack) + 1):
            then_expr, else_expr = then_stack[-1], else_stack[-1]
            if not is_false_jump:
                then_expr, else_expr = else_expr, then_expr
            frame.stack = base_stack + [Expr(
                f"{cond.wrap(4)} ? {then_expr.text} : {else_expr.text}",
                3)]
            return join_idx
        if not then_stmts and len(then_stack) == len(base_stack) + 1:
            then_stmts = [then_stack[-1].text + ";"]
        if not else_stmts and len(else_stack) == len(base_stack) + 1:
            else_stmts = [else_stack[-1].text + ";"]
        frame.stack = base_stack
        cond_text = cond.text if is_false_jump else _negate(cond)
        if not then_stmts and else_stmts:
            flipped = _negate(cond) if is_false_jump else cond.text
            statements.append(f"if ({flipped}) {{")
            statements.extend("  " + s for s in else_stmts)
            statements.append("}")
        elif then_stmts and not else_stmts:
            statements.append(f"if ({cond_text}) {{")
            statements.extend("  " + s for s in then_stmts)
            statements.append("}")
        else:
            statements.append(f"if ({cond_text}) {{")
            statements.extend("  " + s for s in then_stmts)
            statements.append("} else {")
            statements.extend("  " + s for s in else_stmts)
            statements.append("}")
        return join_idx

    # if/else followed by assignment destructuring: both branch
    # join gotos merge into the destructuring entry, so the else
    # branch ends in a goto to the source block and the pattern
    # sits between that goto and the source block:
    #   if_* Lelse; <then>; goto Lsrc; Lelse: <else>; goto Lsrc;
    #   Lpat: dup; for_of_start; ...; Lsrc: <src>; goto Lpat
    # The else branch ends before its trailing goto; resume at the
    # pattern so the bare-pattern handler picks it up.
    if target_idx > i + 1 and \
            instructions[target_idx - 1].name.startswith("goto") and \
            instructions[target_idx - 1].operands:
        src_offset = instructions[target_idx - 1].operands[0]
        src_idx = by_offset.get(src_offset)
        if src_idx is not None and target_idx < src_idx < hi:
            for p in range(target_idx + 1, src_idx - 1):
                if instructions[p].name != "dup" or \
                        instructions[p + 1].name not in (
                            "for_of_start", "to_object") or \
                        not instructions[p - 1].name.startswith("goto") or \
                        not instructions[p - 1].operands or \
                        instructions[p - 1].operands[0] != src_offset:
                    continue
                pat_offset = instructions[p].offset
                if not any(instructions[k].name.startswith("goto")
                           and instructions[k].operands
                           and instructions[k].operands[0] == pat_offset
                           for k in range(src_idx, hi)):
                    continue
                base_stack = list(frame.stack)
                then_stmts = _process(frame, instructions, i + 1,
                                      target_idx - 1, indent, loops)
                frame.stack = list(base_stack)
                else_stmts = _process(frame, instructions, target_idx,
                                      p - 1, indent, loops)
                frame.stack = base_stack
                cond_text = cond.text if is_false_jump else _negate(cond)
                if not then_stmts and else_stmts:
                    flipped = _negate(cond) if is_false_jump \
                        else cond.text
                    statements.append(f"if ({flipped}) {{")
                    statements.extend("  " + s for s in else_stmts)
                    statements.append("}")
                elif then_stmts and not else_stmts:
                    statements.append(f"if ({cond_text}) {{")
                    statements.extend("  " + s for s in then_stmts)
                    statements.append("}")
                else:
                    statements.append(f"if ({cond_text}) {{")
                    statements.extend("  " + s for s in then_stmts)
                    statements.append("} else {")
                    statements.extend("  " + s for s in else_stmts)
                    statements.append("}")
                return p

    # ternary as a destructuring source: both branches end in a
    # goto back to the pattern before this conditional:
    #   Lpat: dup; for_of_start; ...; <cond>; if_* Lelse; <then>;
    #   goto Lpat; Lelse: <else>; goto Lpat
    if target_idx > i + 1 and \
            instructions[target_idx - 1].name.startswith("goto") and \
            instructions[target_idx - 1].operands:
        join_offset = instructions[target_idx - 1].operands[0]
        join_idx = by_offset.get(join_offset)
        if join_offset < ins.offset and join_idx is not None and \
                join_idx + 1 < len(instructions) and \
                instructions[join_idx].name == "dup" and \
                instructions[join_idx + 1].name in (
                    "for_of_start", "to_object"):
            else_end = None
            for e in range(target_idx, min(hi + 1, len(instructions))):
                if not instructions[e].name.startswith("goto") or \
                        not instructions[e].operands or \
                        instructions[e].operands[0] != join_offset:
                    continue
                if any(instructions[k].name.startswith(
                        ("if_false", "if_true"))
                        and instructions[k].operands
                        and by_offset.get(instructions[k].operands[0], -1)
                        > e
                        for k in range(target_idx, e)):
                    continue
                else_end = e
                break
            if else_end is not None:
                base_stack = list(frame.stack)
                then_stmts = _process(frame, instructions, i + 1,
                                      target_idx - 1, indent, loops)
                then_stack = list(frame.stack)
                frame.stack = list(base_stack)
                else_stmts = _process(frame, instructions, target_idx,
                                      else_end, indent, loops)
                else_stack = list(frame.stack)
                if (not then_stmts and not else_stmts
                        and len(then_stack) == len(base_stack) + 1
                        and len(else_stack) == len(base_stack) + 1):
                    then_expr, else_expr = then_stack[-1], else_stack[-1]
                    if not is_false_jump:
                        then_expr, else_expr = else_expr, then_expr
                    frame.stack = base_stack + [Expr(
                        f"{cond.wrap(4)} ? {then_expr.text} : "
                        f"{else_expr.text}", 3)]
                    return else_end + 1
                frame.stack = base_stack
                cond_text = cond.text if is_false_jump else _negate(cond)
                statements.append(f"if ({cond_text}) {{")
                statements.extend("  " + s for s in then_stmts)
                statements.append("} else {")
                statements.extend("  " + s for s in else_stmts)
                statements.append("}")
                return else_end + 1

    # else branch? instruction right before target is goto past it
    else_end_idx = None
    then_hi = target_idx - 1
    if lo_is_goto(instructions, target_idx - 1, i):
        goto_ins = instructions[target_idx - 1]
        # A goto to the loop end / continue target here can be the
        # then branch ending in break/continue (possibly through a
        # finally gosub: drop; goto), not a jump over an else
        # branch; treating it as else-skip drops the break/continue.
        # But a ternary then branch also ends in a goto to its join
        # point, which loop-tail detection may mistake for the
        # continue target.  The two differ in what precedes the
        # goto: a statement branch ends in drop / <ret> completion
        # / a declaration put, a value branch ends in the value
        # itself (an assignment value has a dup before its put).
        prev = instructions[target_idx - 2] if target_idx >= 2 else None
        prev2 = instructions[target_idx - 3] if target_idx >= 3 else None
        abrupt_stmt = prev is not None and (
            prev.name in ("drop", "iterator_close", "close_loc",
                          "define_func")
            or prev.comment == "<ret>"
            or prev.name.startswith(("goto", "if_false", "if_true"))
            or (prev.name.startswith("put_")
                and (prev2 is None or prev2.name != "dup")))
        if goto_ins.operands[0] > target and not (
                abrupt_stmt and _is_abrupt_target(
                    loops, goto_ins.operands[0])):
            else_end_idx = by_offset.get(goto_ins.operands[0], hi)
        elif goto_ins.operands[0] < target:
            # then branch ends in a loop whose exit jumps over the
            # else branch: else runs to that exit target
            exits = [instructions[k].operands[0]
                     for k in range(i + 1, target_idx)
                     if _is_jump(instructions[k].name)
                     and instructions[k].operands
                     and instructions[k].operands[0] > target]
            if exits:
                else_end_idx = by_offset.get(min(exits), hi)
                then_hi = target_idx

    base_stack = list(frame.stack)
    if else_end_idx is not None:
        # clamp to this block: a jump past hi leaves the block, the
        # code beyond hi belongs to an outer context
        then_stmts = _process(frame, instructions, i + 1,
                              min(then_hi, hi), indent, loops)
        then_stack = list(frame.stack)
        frame.stack = list(base_stack)
        else_stmts = _process(frame, instructions, min(target_idx, hi),
                              min(else_end_idx, hi), indent, loops)
        else_stack = list(frame.stack)
        # ternary: both branches leave exactly one value, no statements
        if (
            not then_stmts and not else_stmts
            and len(then_stack) == len(base_stack) + 1
            and len(else_stack) == len(base_stack) + 1
        ):
            then_expr, else_expr = then_stack[-1], else_stack[-1]
            if not is_false_jump:
                then_expr, else_expr = else_expr, then_expr
            frame.stack = base_stack + [Expr(
                f"{cond.wrap(4)} ? {then_expr.text} : {else_expr.text}", 3)]
            return min(else_end_idx, hi)
        frame.stack = base_stack
        cond_text = cond.text if is_false_jump else _negate(cond)
        if not then_stmts and else_stmts:
            # empty then-branch (e.g. labelled-break shape): flip so
            # the recovered form recompiles to a stable shape
            flipped = _negate(cond) if is_false_jump else cond.text
            statements.append(f"if ({flipped}) {{")
            statements.extend("  " + s for s in else_stmts)
            statements.append("}")
        elif then_stmts and not else_stmts:
            statements.append(f"if ({cond_text}) {{")
            statements.extend("  " + s for s in then_stmts)
            statements.append("}")
        else:
            statements.append(f"if ({cond_text}) {{")
            statements.extend("  " + s for s in then_stmts)
            statements.append("} else {")
            statements.extend("  " + s for s in else_stmts)
            statements.append("}")
        return min(else_end_idx, hi)

    then_stmts = _process(frame, instructions, i + 1,
                          min(target_idx, hi), indent, loops)
    frame.stack = base_stack
    cond_text = cond.text if is_false_jump else _negate(cond)
    statements.append(f"if ({cond_text}) {{")
    statements.extend("  " + s for s in then_stmts)
    statements.append("}")
    return min(target_idx, hi)


def lo_is_goto(instructions, idx, after):
    return idx > after and instructions[idx].name.startswith("goto")


def _process_loop(frame, instructions, head_idx, back_gotos, hi, indent,
                  loops, statements, by_offset):
    head_offset = instructions[head_idx].offset
    # a nested loop whose exit jumps straight to this head adds a
    # conditional back jump that is not this loop's tail; the tail
    # is the last unconditional goto back, when one exists
    goto_backs = [idx for idx in back_gotos
                  if instructions[idx].name.startswith("goto")]
    back_idx = max(goto_backs) if goto_backs else max(back_gotos)
    # do-while: backward conditional jump at the tail
    if not goto_backs and \
            instructions[back_idx].name.startswith(("if_true", "if_false")):
        end_offset = instructions[back_idx].offset + instructions[back_idx].size
        # continue jumps to the condition evaluation at the tail,
        # not the head.  An abrupt exit (drop catch slot;
        # [undefined; gosub finally; drop;] goto <cond>) reveals
        # where the condition starts; without one, plain continue
        # already recovers through the conditional-jump shape and
        # the head default is harmless.
        continue_offset = head_offset
        for idx in range(head_idx, back_idx):
            ins = instructions[idx]
            if not ins.name.startswith("goto") or not ins.operands \
                    or idx == head_idx \
                    or instructions[idx - 1].name != "drop":
                continue
            t_idx = by_offset.get(ins.operands[0])
            if t_idx is not None and head_idx < t_idx < back_idx \
                    and back_idx - t_idx <= 8 and not any(
                        _is_jump(instructions[k].name)
                        for k in range(t_idx, back_idx)):
                continue_offset = ins.operands[0]
                break
        loop_ctx = {"head": head_offset, "end": end_offset,
                    "continue": continue_offset}
        body = _process(frame, instructions, head_idx, back_idx, indent,
                        loops + [loop_ctx])
        cond = frame.pop()
        if instructions[back_idx].name.startswith("if_false"):
            cond_text = _negate(cond)
        else:
            cond_text = cond.text
        statements.append("do {")
        statements.extend("  " + s for s in body)
        statements.append(f"}} while ({cond_text});")
        return back_idx + 1
    # condition jump: first conditional jump from head whose target is
    # past the backward goto (the loop exit)
    cond_jump_idx = None
    for idx in range(head_idx, back_idx):
        ins = instructions[idx]
        if ins.name.startswith(("if_false", "if_true")) and (
                ins.operands[0] > instructions[back_idx].offset
                # exit straight to an outer loop head
                or ins.operands[0] < head_offset):
            cond_jump_idx = idx
            break
    def emit_infinite():
        # break target: nearest jump out past the tail goto
        exits = [instructions[k].operands[0]
                 for k in range(head_idx, back_idx)
                 if _is_jump(instructions[k].name)
                 and instructions[k].operands
                 and instructions[k].operands[0]
                 > instructions[back_idx].offset]
        body = _process(
            frame, instructions, head_idx, back_idx, indent,
            loops + [{"head": head_offset,
                      "end": min(exits) if exits else -1,
                      "continue": head_offset}])
        statements.append("for (;;) {")
        statements.extend("  " + s for s in body)
        statements.append("}")
        return back_idx + 1

    if cond_jump_idx is None:
        # infinite loop: for (;;) { body }
        return emit_infinite()

    cond_jump = instructions[cond_jump_idx]
    end_offset = cond_jump.operands[0]
    end_idx = by_offset.get(end_offset, hi) \
        if end_offset > instructions[back_idx].offset else back_idx + 1

    # Evaluate the head segment as the condition.  A while(1) /
    # for(;;) loop has no condition jump at the head, so the
    # first exit jump is a break inside the body and the head
    # segment contains whole statements (i++; if (...) break;):
    # mistaking that break for the loop condition drops the body
    # statements.  A real condition is a bare expression and
    # produces no statements.
    snapshot = (list(frame.stack), dict(frame.declared),
                set(frame.local_declared), frame.skip_drops,
                set(frame.skip_indices), dict(frame.loc_rename),
                set(frame.pending_decl), dict(frame.var_ref_rename),
                dict(frame.arg_rename), set(frame.emitted_funcs),
                list(frame.statements))
    cond_stmts = _process(frame, instructions, head_idx,
                          cond_jump_idx, indent, loops)
    if cond_stmts:
        (frame.stack, frame.declared, frame.local_declared,
         frame.skip_drops, frame.skip_indices, frame.loc_rename,
         frame.pending_decl, frame.var_ref_rename,
         frame.arg_rename, frame.emitted_funcs,
         frame.statements) = snapshot
        return emit_infinite()
    cond = frame.pop()
    if cond_jump.name.startswith("if_true"):
        cond_text = _negate(cond)
    else:
        cond_text = cond.text

    body_lo = cond_jump_idx + 1
    # body runs to the exit; only a tail goto back to the head is
    # excluded (a nested loop exit may jump to the head instead)
    body_end = end_idx
    if end_idx > body_lo and instructions[end_idx - 1].name.startswith("goto") \
            and instructions[end_idx - 1].operands \
            and instructions[end_idx - 1].operands[0] == head_offset:
        body_end = end_idx - 1
    elif any(_is_jump(instructions[k].name) and instructions[k].operands
             and instructions[back_idx].offset < instructions[k].operands[0]
             < end_offset
             for k in range(head_idx)):
        # code between the tail goto and the exit is jumped into
        # from before the loop (an else branch), not loop body
        body_end = back_idx
    # loop followed by assignment destructuring: the exit jump
    # merges into the destructuring entry, so it targets the source
    # block and the pattern sits between the back goto and it:
    #   Lhead: <cond>; if_* Lsrc; <body>; goto Lhead; Lpat: dup;
    #   for_of_start; ...; goto Lafter; Lsrc: <src>; goto Lpat
    # The pattern is not loop body; resume there after the loop.
    resume_idx = end_idx
    pat_idx = back_idx + 1
    if end_idx < hi and pat_idx + 1 < end_idx and \
            instructions[pat_idx].name == "dup" and \
            instructions[pat_idx + 1].name in (
                "for_of_start", "to_object") and \
            any(instructions[k].name.startswith("goto")
                and instructions[k].operands
                and instructions[k].operands[0]
                == instructions[pat_idx].offset
                for k in range(end_idx, hi)):
        body_end = back_idx
        resume_idx = pat_idx
    # continue target: a jump inside the body landing in its tail;
    # the tail from there to the backward goto is the increment
    continue_offset = None
    for idx in range(body_lo, body_end):
        ins = instructions[idx]
        # yield guard (yield; if_false L; [await;] return_async; L: drop)
        # jumps into the tail but is not a continue: L is the drop of the
        # sent value, the increment (if any) starts after it
        if ins.name.startswith("if_false") and idx > body_lo \
                and instructions[idx - 1].name == "yield" \
                and idx + 1 < body_end and (
                    instructions[idx + 1].name == "return_async"
                    or (instructions[idx + 1].name == "await"
                        and idx + 2 < body_end
                        and instructions[idx + 2].name == "return_async")):
            continue
        # assignment destructuring jumps into the tail but is not a
        # continue: entry goto lands on the source block, tail goto
        # lands on the drop of the assignment result
        if ins.name.startswith("goto") and idx + 2 < body_end and \
                instructions[idx + 1].name == "dup" and \
                instructions[idx + 2].name in ("to_object", "for_of_start"):
            continue
        if ins.name.startswith("goto") and idx >= 2 and \
                instructions[idx - 1].name == "drop" and \
                (instructions[idx - 2].name.startswith("put_")
                 or instructions[idx - 2].name == "iterator_close"):
            continue
        if _is_jump(ins.name) and ins.operands:
            t = ins.operands[0]
            if instructions[body_lo].offset < t < instructions[body_end].offset \
                    and t != head_offset:
                # candidate only if it is past the body's own statements:
                # take the smallest such target that other jumps also use
                if continue_offset is None or t < continue_offset:
                    # ignore jumps that are part of nested ifs: their target
                    # is followed by more body code, not just increment+goto;
                    # heuristic: increment region is short (<= 6 instructions)
                    t_idx = by_offset.get(t)
                    # an else/ternary branch starts right after a goto
                    # that jumps over it; a real increment does not
                    is_else = t_idx is not None and t_idx > body_lo and \
                        instructions[t_idx - 1].name.startswith("goto") \
                        and instructions[t_idx - 1].operands \
                        and instructions[t_idx - 1].operands[0] > t
                    if t_idx is not None and not is_else \
                            and body_end - t_idx <= 6 and not any(
                                _is_jump(instructions[k].name)
                                for k in range(t_idx, body_end)) and (
                            # a real increment region self-increments,
                            # or a plain goto (continue) lands on it;
                            # an else branch at the tail does neither
                            any(instructions[k].name in (
                                "inc_loc", "dec_loc", "post_inc", "post_dec")
                                for k in range(t_idx, body_end))
                            or any(instructions[k].name.startswith("goto")
                                   and instructions[k].operands
                                   and instructions[k].operands[0] == t
                                   for k in range(body_lo, body_end))):
                        continue_offset = t
    tail_increment = False
    if continue_offset is None:
        # increment tail pattern (get/post_inc/put/drop) with no continue
        # jumping to the head: safe to present as a for-loop increment
        has_continue = any(
            _is_jump(instructions[k].name) and instructions[k].operands
            and instructions[k].operands[0] == head_offset
            for k in range(body_lo, body_end)
        )
        tail = instructions[max(body_lo, body_end - 4):body_end]
        if not has_continue and len(tail) == 4 \
                and tail[1].name in ("post_inc", "post_dec") \
                and tail[2].name.startswith("put_") and tail[3].name == "drop":
            continue_offset = tail[0].offset
            tail_increment = True
    body_hi = by_offset[continue_offset] if continue_offset else body_end

    loop_ctx = {"head": head_offset, "end": end_offset,
                "continue": continue_offset or head_offset}
    body = _process(frame, instructions, body_lo, body_hi, indent,
                    loops + [loop_ctx])

    increment_stmts = []
    if continue_offset:
        increment_stmts = _process(frame, instructions, body_hi, body_end,
                                   indent, loops + [loop_ctx])
        increment_stmts = [s for s in increment_stmts
                           if "/* goto" not in s
                           and "stack underflow" not in s]

    # for-loop form if previous statement initializes the increment var
    init = None
    if increment_stmts and statements:
        inc_text = increment_stmts[-1].rstrip(";")
        var = re.split(r"[^A-Za-z0-9_$]", inc_text)[0]
        prev = statements[-1]
        if re.match(rf"(let|var|const) {re.escape(var)} = ", prev) or \
                re.match(rf"{re.escape(var)} = ", prev):
            init = prev.rstrip(";")
    # a continue in the body must run the increment: while form
    # with the increment at the body tail would skip it, so use
    # for form whenever the body continues
    body_continues = any("continue;" in s for s in body)
    # a let/const init pulled into a for head also restores the
    # per-iteration binding closures/eval in the body capture;
    # while form would share one binding across iterations.  Only
    # when the variable is not referenced after the loop, since
    # the for head shrinks its scope to the loop.
    let_init_for = False
    if tail_increment and init is not None \
            and init.startswith(("let ", "const ")):
        tail_put = instructions[body_end - 2] \
            if body_end >= 2 else None
        if tail_put is not None and tail_put.name.startswith("put_loc"):
            idx = tail_put.operands[0]
            let_init_for = not any(
                ins.name.startswith(("get_loc", "put_loc", "set_loc"))
                and ins.operands and ins.operands[0] == idx
                for ins in instructions[resume_idx:])
    if len(increment_stmts) == 1 and (
            not tail_increment or let_init_for) and (
            init is not None or body_continues):
        if init is not None:
            statements.pop()
        inc = increment_stmts[0].rstrip(";")
        statements.append(f"for ({init or ''}; {cond_text}; {inc}) {{")
        statements.extend("  " + s for s in body)
        statements.append("}")
    elif increment_stmts:
        statements.append(f"while ({cond_text}) {{")
        statements.extend("  " + s for s in body)
        statements.extend("  " + s for s in increment_stmts)
        statements.append("}")
    else:
        statements.append(f"while ({cond_text}) {{")
        statements.extend("  " + s for s in body)
        statements.append("}")
    return resume_idx



def _default_expr_text(frame, instructions, lo, hi):
    """Evaluate instructions[lo:hi] as an expression, return its text."""
    saved = frame.stack
    frame.stack = []
    try:
        _process(frame, instructions, lo, hi, 0, [])
        if not frame.stack:
            return None
        return frame.stack[-1].text
    finally:
        frame.stack = saved


def _object_member_field(frame, instructions, j, by_offset):
    """Parse a member-target object pattern field at dup.

    Shape: dup; <obj>; swap; get_field 'p'; [default]; put_field
    'x'  -- or <obj>; <key>; rot3l; get_field 'p'; put_array_el,
    or swap form ending get_var_ref #x; put_private_field.
    Returns (field_text, index_after_put) or None."""
    hi = len(instructions)
    for k in range(j + 2, min(hi - 1, j + 128)):
        if instructions[k].name not in ("swap", "rot3l"):
            continue
        get_ins = instructions[k + 1]
        if not get_ins.name.startswith("get_field") or \
                get_ins.name.startswith("get_field2"):
            continue
        field = str(get_ins.operands[0])
        m = k + 2
        default = None
        if m + 3 < hi and instructions[m].name == "dup" and \
                instructions[m + 1].name == "is_undefined" and \
                instructions[m + 2].name.startswith("if_false") and \
                instructions[m + 3].name == "drop":
            target_idx = by_offset.get(instructions[m + 2].operands[0])
            if target_idx is None:
                continue
            default = _default_expr_text(
                frame, instructions, m + 4, target_idx)
            if default is None:
                continue
            m = target_idx
        private = None
        if m + 1 < hi and instructions[m].name.startswith(
                "get_var_ref") and \
                instructions[m + 1].name == "put_private_field":
            private = frame.var_ref_name(instructions[m].operands[0])
            put_ins, end = instructions[m + 1], m + 2
        elif m < hi and instructions[m].name in (
                "put_field", "put_array_el"):
            put_ins, end = instructions[m], m + 1
        else:
            continue
        if (instructions[k].name == "rot3l") != \
                (put_ins.name == "put_array_el"):
            continue
        target = _member_target(
            frame, instructions, j + 1, k, put_ins, private)
        if target is None:
            continue
        text = f"{field}: {target}"
        if default is not None:
            text += f" = {default}"
        return text, end
    return None


def _object_rest_target(frame, instructions, j):
    """Parse an object pattern rest element at j.

    Shape: [<ref>;] object; copy_data_properties; put_x, where a
    member rest target (({p: a, ...o.rest} = ...)) pushes its
    reference before the object.  Returns (text, index_after_put)
    or None."""
    hi = len(instructions)
    if j >= hi or instructions[j].name in ("dup", "drop") or \
            instructions[j].name.startswith("get_field"):
        return None
    for m in range(j, min(hi - 1, j + 128)):
        if instructions[m].name != "object" or \
                instructions[m + 1].name != "copy_data_properties":
            continue
        k = m + 2
        private = None
        if k + 1 < hi and instructions[k].name.startswith(
                "get_var_ref") and \
                instructions[k + 1].name == "put_private_field":
            private = frame.var_ref_name(instructions[k].operands[0])
            put_ins, end = instructions[k + 1], k + 2
        elif k < hi and instructions[k].name.startswith("put_"):
            put_ins, end = instructions[k], k + 1
        else:
            continue
        if end >= hi or instructions[end].name != "drop":
            continue
        if m == j:
            target = _put_target(frame, put_ins)
        else:
            target = _member_target(
                frame, instructions, j, m, put_ins, private)
        if target:
            return f"...{target}", end
    return None


def _parse_pattern(frame, instructions, p, by_offset):
    """Parse a destructuring pattern starting at to_object/for_of_start.

    The value being destructured is on top of the stack. Returns
    (pattern_text, index_after_pattern) or None if the shape is not
    recognised. Empty patterns ({} / []) bind no name but still check
    the value, so they must be recovered, not dropped.
    """
    if p >= len(instructions):
        return None
    ins = instructions[p]
    if ins.name == "for_of_start":
        names, j = _array_pattern_names(
            frame, instructions, p + 1, len(instructions), 0, [],
            by_offset)
        if j >= len(instructions) or \
                instructions[j].name != "iterator_close":
            return None
        seen = set()
        deduped = []
        for n in names:
            if n and IDENT.fullmatch(n) and n in seen:
                k = 2
                while f"{n}${k}" in seen:
                    k += 1
                n = f"{n}${k}"
            if n:
                seen.add(n)
            deduped.append(n)
        return "[" + ", ".join(deduped) + "]", j + 1
    if ins.name != "to_object":
        return None
    names = []
    j = p + 1
    if j + 1 < len(instructions) and instructions[j].name == "object" \
            and instructions[j + 1].name == "swap":
        # {...rest} with no excluded fields:
        # to_object; object; swap; [<ref>;] object;
        # copy_data_properties; put rest; drop; drop
        rest = _object_rest_target(frame, instructions, j + 2)
        if rest is None:
            return None
        end = rest[1]
        while end < len(instructions) \
                and instructions[end].name == "drop":
            end += 1
        return "{" + rest[0] + "}", end
    if j < len(instructions) and instructions[j].name == "object":
        # rest with excluded fields: object; (null; define_field
        # 'x')*; swap; <fields>; [<ref>;] object;
        # copy_data_properties; put rest; drop; drop
        k = j + 1
        while k + 1 < len(instructions) \
                and instructions[k].name == "null" \
                and instructions[k + 1].name == "define_field":
            k += 2
        if k > j + 1 and k < len(instructions) \
                and instructions[k].name == "swap":
            j = k + 1
    while j < len(instructions):
        cur = instructions[j]
        if cur.name == "drop":
            return "{" + ", ".join(names) + "}", j + 1
        if cur.name == "dup" and j + 1 < len(instructions) and not (
                instructions[j + 1].name.startswith("get_field")
                and not instructions[j + 1].name.startswith(
                    "get_field2")):
            # member target field: dup; <ref>; swap/rot3l; ...
            member = _object_member_field(
                frame, instructions, j, by_offset)
            if member is None:
                return None
            names.append(member[0])
            j = member[1]
            continue
        if cur.name != "dup" and not cur.name.startswith("get_field"):
            rest = _object_rest_target(frame, instructions, j)
            if rest is not None:
                names.append(rest[0])
                end = rest[1]
                while end < len(instructions) \
                        and instructions[end].name == "drop":
                    end += 1
                return "{" + ", ".join(names) + "}", end
        if cur.name.startswith("get_field2"):
            field = str(cur.operands[0])
            j += 1
        elif cur.name == "dup" and j + 1 < len(instructions) and \
                instructions[j + 1].name.startswith("get_field") and \
                not instructions[j + 1].name.startswith("get_field2"):
            field = str(instructions[j + 1].operands[0])
            j += 2
        else:
            return None
        if j + 3 < len(instructions) and instructions[j].name == "dup" \
                and instructions[j + 1].name == "is_undefined" \
                and instructions[j + 2].name.startswith("if_true") \
                and instructions[j + 3].name in ("to_object",
                                                 "for_of_start"):
            parsed = _pattern_default(frame, instructions, j, by_offset)
            if parsed is None:
                return None
            pattern, default, j, _skip = parsed
            names.append(f"{field}: {pattern} = {default}")
            continue
        if j < len(instructions) and instructions[j].name in (
                "to_object", "for_of_start"):
            parsed = _parse_pattern(frame, instructions, j, by_offset)
            if parsed is None:
                return None
            names.append(f"{field}: {parsed[0]}")
            j = parsed[1]
            continue
        default = None
        if j + 3 < len(instructions) and instructions[j].name == "dup" \
                and instructions[j + 1].name == "is_undefined" \
                and instructions[j + 2].name.startswith("if_false") \
                and instructions[j + 3].name == "drop":
            target_idx = by_offset.get(instructions[j + 2].operands[0])
            if target_idx is None:
                return None
            default = _default_expr_text(
                frame, instructions, j + 4, target_idx)
            if default is None:
                return None
            j = target_idx
        if j >= len(instructions) or \
                not instructions[j].name.startswith("put_"):
            return None
        target = _put_target(frame, instructions[j])
        if target is None:
            return None
        j += 1
        text = field if field == target else f"{field}: {target}"
        if default is not None:
            text += f" = {default}"
        names.append(text)
    return None


def _pattern_default(frame, instructions, k, by_offset):
    """Parse '<pattern> = <default>' at a dup/is_undefined/if_true.

    Shape: dup; is_undefined; if_true Ldef; <pattern>; [goto Lnext;]
    Ldef: drop; <default>; goto <pattern>; Lnext: ...
    (When the body is a lone return_undef it sits where the goto
    would be, before Ldef.) Returns (pattern, default, next_idx,
    skip_indices) or None. next_idx is where execution continues
    after the pattern; the default block is not part of it.
    """
    if k + 3 >= len(instructions) or instructions[k].name != "dup" \
            or instructions[k + 1].name != "is_undefined" \
            or not instructions[k + 2].name.startswith("if_true"):
        return None
    p = k + 3
    parsed = _parse_pattern(frame, instructions, p, by_offset)
    if parsed is None:
        return None
    pattern, end = parsed
    skip = set(range(k, end))
    if end < len(instructions) and instructions[end].name.startswith("goto"):
        next_idx = by_offset.get(instructions[end].operands[0])
        if next_idx is None:
            return None
        skip.add(end)
    else:
        next_idx = end
    def_idx = by_offset.get(instructions[k + 2].operands[0])
    if def_idx is None or def_idx >= len(instructions) \
            or instructions[def_idx].name != "drop":
        return None
    pattern_offset = instructions[p].offset
    m = def_idx + 1
    while m < len(instructions) and not (
            instructions[m].name.startswith("goto")
            and instructions[m].operands
            and instructions[m].operands[0] == pattern_offset):
        m += 1
    if m >= len(instructions):
        return None
    default = _default_expr_text(frame, instructions, def_idx + 1, m)
    if default is None:
        return None
    skip.update(range(def_idx, m + 1))
    return pattern, default, next_idx, skip


def _param_info(func, resolve_atom):
    """Detect default/rest parameters from the prologue bytecode."""
    instructions = disassemble(func, resolve_atom)
    defaults = {}
    patterns = {}
    rest_idx = None
    skip = set()
    by_offset = {ins.offset: i for i, ins in enumerate(instructions)}
    for idx, ins in enumerate(instructions):
        if ins.name == "rest":
            rest_idx = ins.operands[0]
            nxt = instructions[idx + 1] if idx + 1 < len(instructions) \
                else None
            if nxt is not None and nxt.name in ("for_of_start",
                                                "to_object"):
                # rest destructuring, possibly with element defaults
                # or an empty pattern: rest N; <pattern>
                frame = _Frame(func, resolve_atom)
                parsed = _parse_pattern(
                    frame, instructions, idx + 1, by_offset)
                if parsed is not None:
                    patterns[rest_idx] = parsed[0]
                    skip.update(range(idx, parsed[1]))
                    continue
            if nxt is not None and nxt.name == "for_of_start":
                # rest destructuring: rest N; for_of_start; ...;
                # iterator_close -- the pattern is not counted in
                # arg_count, its bindings are locals
                frame = _Frame(func, resolve_atom)
                names = []
                j = idx + 2
                while j < len(instructions) and \
                        instructions[j].name != "iterator_close":
                    if instructions[j].name.startswith("put_loc"):
                        names.append(frame.loc_name(
                            instructions[j].operands[0]))
                    j += 1
                if names:
                    patterns[rest_idx] = "[" + ", ".join(names) + "]"
                    skip.update(range(idx, j + 1))
                    continue
            if nxt is not None and nxt.name == "to_object":
                # rest object destructuring: rest N; to_object;
                # dup; get_field; put_loc; ...; drop
                frame = _Frame(func, resolve_atom)
                names = []
                j = idx + 2
                while j + 2 < len(instructions) and \
                        instructions[j].name == "dup" and \
                        instructions[j + 1].name.startswith("get_field"):
                    field = str(instructions[j + 1].operands[0])
                    target = frame.loc_name(instructions[j + 2].operands[0]) \
                        if instructions[j + 2].name.startswith("put_loc") \
                        else field
                    names.append(field if field == target
                                 else f"{field}: {target}")
                    j += 3
                if names:
                    patterns[rest_idx] = "{" + ", ".join(names) + "}"
                    skip.update(range(idx, j + 1))  # through drop
                    continue
            # rest; set_loc; put_arg sequence
            skip.update({idx, idx + 1})
        if ins.name.startswith("get_arg") and idx + 4 < len(instructions) \
                and instructions[idx + 1].name == "dup" \
                and instructions[idx + 2].name == "is_undefined" \
                and instructions[idx + 3].name.startswith("if_true") \
                and instructions[idx + 4].name in ("to_object",
                                                   "for_of_start"):
            # destructuring parameter with a default, e.g.
            # ({} = eval("1")) => ...: get_argN; dup; is_undefined;
            # if_true Ldef; <pattern>; goto Lbody; Ldef: drop;
            # <default>; goto <pattern>; Lbody: ...
            arg_idx = ins.operands[0]
            frame = _Frame(func, resolve_atom)
            parsed = _pattern_default(
                frame, instructions, idx + 1, by_offset)
            if parsed is not None:
                pattern, default, _next_idx, pat_skip = parsed
                patterns[arg_idx] = pattern
                defaults[arg_idx] = default
                skip.add(idx)
                skip.update(pat_skip)
                continue
        if ins.name.startswith("get_arg") and idx + 3 < len(instructions) \
                and instructions[idx + 1].name == "dup" \
                and instructions[idx + 2].name == "is_undefined" \
                and instructions[idx + 3].name.startswith("if_false"):
            # get_argN; dup; is_undefined; if_false L; drop; <default>;
            # set_argN; L: put_loc who
            arg_idx = ins.operands[0]
            frame = _Frame(func, resolve_atom)
            j = idx + 5  # skip drop
            stmts = []
            while j < len(instructions) and not instructions[j].name.startswith("set_arg"):
                j = _exec_one(frame, instructions, j, 0, stmts)
            if j < len(instructions) and frame.stack:
                defaults[arg_idx] = frame.stack[-1].text
                skip.update(range(idx, j + 2))  # through set_arg and put_loc
        if ins.name.startswith("get_arg") and idx + 1 < len(instructions):
            arg_idx = ins.operands[0]
            # A destructuring parameter is unnamed in vardefs; a named
            # arg followed by for_of_start/to_object in the body (e.g.
            # `for (const x of xs)`) is ordinary code, not a pattern.
            if arg_idx < len(func.vardefs) and \
                    func.vardefs[arg_idx].name is not None:
                continue
            frame = _Frame(func, resolve_atom)
            if instructions[idx + 1].name in ("for_of_start", "to_object"):
                parsed = _parse_pattern(
                    frame, instructions, idx + 1, by_offset)
                if parsed is not None:
                    patterns[arg_idx] = parsed[0]
                    skip.update(range(idx, parsed[1]))
                    continue
            if instructions[idx + 1].name == "for_of_start":
                names = []
                j = idx + 2
                while j < len(instructions) and \
                        instructions[j].name != "iterator_close":
                    if instructions[j].name.startswith("put_loc"):
                        names.append(frame.loc_name(instructions[j].operands[0]))
                    j += 1
                if names:
                    seen_n = set()
                    deduped = []
                    for n in names:
                        if n in seen_n:
                            k = 2
                            while f"{n}${k}" in seen_n:
                                k += 1
                            n = f"{n}${k}"
                        seen_n.add(n)
                        deduped.append(n)
                    patterns[arg_idx] = "[" + ", ".join(deduped) + "]"
                    skip.update(range(idx, j + 1))
            elif instructions[idx + 1].name == "to_object":
                names = []
                j = idx + 2
                while j + 2 < len(instructions) and \
                        instructions[j].name == "dup" and \
                        instructions[j + 1].name.startswith("get_field"):
                    field = str(instructions[j + 1].operands[0])
                    target = frame.loc_name(instructions[j + 2].operands[0]) \
                        if instructions[j + 2].name.startswith("put_loc") else field
                    names.append(field if field == target
                                 else f"{field}: {target}")
                    j += 3
                if names:
                    patterns[arg_idx] = "{" + ", ".join(names) + "}"
                    skip.update(range(idx, j + 1))  # through drop
    return defaults, rest_idx, skip, patterns


def _mark_param_prologue(frame, func, resolve_atom):
    _, _, skip, _ = _param_info(func, resolve_atom)
    frame.skip_indices = skip


def _contains_eval(func: Function, resolve_atom) -> bool:
    # only this function's own eval: a nested function's eval
    # referencing an outer local by name would also break under
    # renaming, but treating every ancestor as eval-containing
    # leaves duplicate top-level declarations unrenamed and the
    # recovered script does not compile at all
    return any(ins.name in ("eval", "apply_eval")
               for ins in disassemble(func, resolve_atom))


def _function_source(func: Function, resolve_atom, indent: int,
                     exports=None, declared=None) -> list[str]:
    frame = _Frame(func, resolve_atom)
    # direct eval resolves names in this scope by their original
    # spelling, so shadow-renaming a local breaks eval'd code that
    # references it; keep original names when eval is present.
    # Top-level scripts are excluded: their duplicate declarations
    # are global bindings flattened out of blocks, and unrenamed
    # they collide and the recovered script does not compile.
    rename = func.name == "<eval>" \
        or not _contains_eval(func, resolve_atom)
    seen = set()
    for i in range(min(func.arg_count, len(func.vardefs))):
        name = str(func.vardefs[i].name)
        if name in seen and name != "None":
            n = 2
            while f"{name}${n}" in seen:
                n += 1
            frame.arg_rename[i] = f"{name}${n}"
            seen.add(frame.arg_rename[i])
        else:
            seen.add(name)
    for idx, cv in enumerate(func.closure_vars):
        name = str(cv.name)
        if name in seen and not name.startswith("<"):
            n = 2
            while f"{name}${n}" in seen:
                n += 1
            frame.var_ref_rename[idx] = f"{name}${n}"
            seen.add(frame.var_ref_rename[idx])
        else:
            seen.add(name)
    for idx in range(func.var_count):
        vd_idx = func.arg_count + idx
        if vd_idx >= len(func.vardefs):
            break
        name = str(func.vardefs[vd_idx].name)
        if rename and name in seen and not name.startswith("<"):
            n = 2
            while f"{name}${n}" in seen:
                n += 1
            frame.loc_rename[idx] = f"{name}${n}"
            seen.add(frame.loc_rename[idx])
        else:
            seen.add(name)
    for name, kind in (declared or {}).items():
        frame.declared[name] = kind
    for name in exports or []:
        frame.declared[name] = "const"
    _mark_param_prologue(frame, func, resolve_atom)
    instructions = disassemble(func, resolve_atom)
    statements = _process(frame, instructions, 0, len(instructions),
                          indent, [])
    if statements and statements[-1] == "return;":
        statements.pop()
    # drop compiler-generated parameter copies (let a$2 = a;) when the
    # copy is never referenced: keeping them makes each round trip
    # add another copy
    filtered = []
    for stmt in statements:
        m = re.fullmatch(
            r"(?:let|const|var) ([A-Za-z_$][\w$]*\$\d+) = "
            r"([A-Za-z_$][\w$]*);", stmt.strip())
        if m and not any(
                re.search(rf"\b{re.escape(m.group(1))}\b", other)
                for other in statements if other is not stmt):
            continue
        filtered.append(stmt)
    statements = filtered
    # top-level var without initializer never gets a put at this
    # level; emit its declaration or recompilation turns it into an
    # undeclared global with a different bytecode shape
    missing_vars = [
        name for name, kind in (declared or {}).items()
        if kind == "var" and name not in frame.local_declared
        and not any(s.startswith((f"function {name}(",
                                  f"async function {name}(",
                                  f"function* {name}("))
                    for s in statements)
    ]
    if missing_vars:
        statements = [f"var {name};" for name in missing_vars] + statements
    # function declarations hoist; emit them first for stability
    decls = [s for s in statements if s.startswith(
        ("function ", "async function ", "function* "))]
    if decls:
        statements = decls + [s for s in statements if s not in decls]
    if func.is_strict:
        # strictness changes this-boxing, eval scope and assignment
        # to undeclared names; restore it with a directive.  A
        # directive is a SyntaxError with non-simple parameters
        # (defaults/rest/patterns), which only occur in code that
        # is strict through its context (module/class) anyway.
        defaults, rest_idx, _, patterns = _param_info(func,
                                                      resolve_atom)
        if not defaults and rest_idx is None and not patterns:
            statements = ['"use strict";'] + [
                s for s in statements if s != '"use strict";']
    # var locals whose declaration was never emitted (initializer
    # kept as an assignment expression by set_loc, or no
    # initializer): hoist the declaration, as var itself hoists,
    # or the assignment creates a global / throws in strict mode
    hoisted = []
    for idx in range(func.var_count):
        if ("loc", idx) in frame.local_declared \
                or frame.loc_kind(idx) != "var" \
                or frame.loc_var_kind(idx) != 0:
            continue
        name = frame.loc_name(idx)
        if not IDENT.match(name) or name in ("this", "arguments"):
            continue
        if any(s.startswith((f"var {name} =", f"var {name};",
                             f"function {name}("))
               for s in statements):
            continue
        # a same-named let/const in this body (a destructuring
        # target the var slot also serves, or a shadow in a nested
        # block) would collide with or rename against the hoist
        if re.search(rf"\b(?:let|const)\b[^;]*\b{re.escape(name)}\b",
                     "\n".join(statements)):
            continue
        hoisted.append(f"var {name};")
    if hoisted:
        at = 1 if statements[:1] == ['"use strict";'] else 0
        statements = statements[:at] + hoisted + statements[at:]
    pad = "  " * indent
    return [pad + stmt for stmt in statements]


def _exec_one(frame, instructions, i, indent, statements):
    """Execute one straight-line instruction; return next index."""
    func = frame.func
    resolve_atom = frame.resolve_atom
    frame.statements = statements
    ins = instructions[i]
    name, ops = ins.name, ins.operands
    nxt = instructions[i + 1] if i + 1 < len(instructions) else None

    # assignment to the immutable function-name binding (sloppy):
    # <value>; dup; drop, leaving the value as assignment result
    if name == "dup" and nxt is not None and nxt.name == "drop":
        fname = None
        for vd in func.vardefs:
            if vd.var_kind == 4:
                fname = str(vd.name)
                break
        if fname is None:
            for cv in func.closure_vars:
                if cv.var_kind == 4:
                    fname = str(cv.name)
                    break
        if fname is not None:
            value = frame.pop()
            frame.stack.append(Expr(f"{fname} = {value.text}", 2))
            return i + 2

    # assignment pattern: dup; put_X; drop  ->  X = expr;
    if (
        name == "dup" and nxt is not None
        and nxt.name.startswith("put_")
        and i + 2 < len(instructions)
        and instructions[i + 2].name in ("drop", "put_loc", "put_loc0")
    ):
        value = frame.pop()
        target = _put_target(frame, nxt)
        if target is not None:
            if value.func is not None:
                key = (str(value.func.name), value.func.bytecode)
                if key in frame.emitted_funcs and target == str(value.func.name):
                    return i + 3
                frame.emitted_funcs.add(key)
            if value.text in (f"++{target}", f"--{target}"):
                frame.statements.append(f"{value.text};")
            else:
                frame.statements.append(f"{target} = {value.text};")
            return i + 3
    if name == "dup" and nxt is not None and nxt.name.startswith("put_"):
        target = _put_target(frame, nxt)
        if target is not None and target != "this" and not target.startswith("<"):
            value = frame.pop()
            if value.func is not None:
                frame.emitted_funcs.add(
                    (str(value.func.name), value.func.bytecode))
            if value.text in (f"++{target}", f"--{target}"):
                frame.stack.append(value)
            else:
                frame.stack.append(Expr(f"{target} = {value.text}", 2))
            return i + 2

    # with/var scope resolution chain: one identifier reference
    chain = _parse_scope_chain(frame, instructions, i)
    if chain is not None:
        kind, ref_name, end, fallback = chain
        if name.startswith("with_"):
            frame.pop()  # scope object left by the with entry
        if kind in ("get_var", "get_var_undef"):
            frame.stack.append(Expr(
                ref_name, global_eval=(ref_name == "eval")))
        elif kind == "get_ref":
            frame.stack.append(Expr("undefined"))
            frame.stack.append(Expr(
                ref_name, global_eval=(ref_name == "eval")))
        elif kind == "make_ref":
            decl = ""
            if fallback.name == "make_loc_ref" \
                    and frame.loc_kind(fallback.operands[1]) == "var" \
                    and ("loc", fallback.operands[1]) \
                    not in frame.local_declared:
                decl = "var "
                frame.local_declared.add(("loc", fallback.operands[1]))
            frame.stack.append(Expr("/* ref */"))
            frame.stack.append(Expr(ref_name, ref_name=ref_name,
                                    ref_decl=decl))
        elif kind == "put_var":
            # stack: result copy, value to store.  The copy is the
            # assignment result (or the old value for x++).
            value = frame.pop()
            result = frame.stack[-1] if frame.stack else None
            if result is not None and value.text == ref_name \
                    and result.text in (f"{ref_name}++",
                                        f"{ref_name}--"):
                pass  # post-inc/dec write-back; result already right
            elif result is not None and result.text == value.text:
                if value.text == f"{ref_name} + 1":
                    frame.stack[-1] = Expr(f"++{ref_name}", 15)
                elif value.text == f"{ref_name} - 1":
                    frame.stack[-1] = Expr(f"--{ref_name}", 15)
                else:
                    frame.stack[-1] = Expr(
                        f"{ref_name} = {value.text}", 2)
            else:
                frame.statements.append(f"{ref_name} = {value.text};")
        elif kind == "delete_var":
            frame.stack.append(Expr(f"delete {ref_name}", 14))
        return end

    if name.startswith("push_") and name[5:].isdigit():
        frame.stack.append(Expr(name[5:]))
    elif name == "push_empty_string":
        frame.stack.append(Expr('""'))
    elif name == "push_bigint_i32":
        frame.stack.append(Expr(f"{ops[0]}n"))
    elif name == "regexp":
        frame.pop()  # compiled bytecode
        pattern = frame.pop()
        try:
            raw = json.loads(pattern.text)
        except Exception:
            raw = pattern.text.strip('"')
        frame.stack.append(Expr("/" + re.sub(r"(?<!\\)/", r"\\/", raw) + "/"))
    elif name == "push_minus1":
        frame.stack.append(Expr("-1", prec=15))
    elif name in ("push_i8", "push_i16", "push_i32"):
        frame.stack.append(Expr(str(ops[0]), 14 if ops[0] < 0 else 20))
    elif name in ("push_const", "push_const8", "fclosure", "fclosure8"):
        const = func.cpool[ops[0]] if ops[0] < len(func.cpool) else None
        if isinstance(const, Function):
            frame.stack.append(Expr(
                _function_expr(const, resolve_atom, indent), prec=3,
                func=const))
        else:
            frame.stack.append(literal(const))
    elif name == "push_atom_value":
        frame.stack.append(literal(ops[0]))
    elif name in ("undefined", "null", "push_false", "push_true", "push_this"):
        frame.stack.append(Expr({
            "undefined": "undefined", "null": "null",
            "push_false": "false", "push_true": "true",
            "push_this": "this",
        }[name]))
    elif name in BINARY:
        op, prec = BINARY[name]
        right, left = frame.pop(), frame.pop()
        if name == "add" and (left.template or right.template
                              or left.text.startswith("`")):
            frame.stack.append(_template_join(left, right))
            return i + 1
        # ** is right-associative and rejects unary left operand
        left_min = prec + 1 if name == "pow" else prec
        frame.stack.append(Expr(
            f"{left.wrap(left_min)} {op} {right.wrap(prec + 1)}", prec))
    elif name in UNARY:
        operand = frame.pop()
        frame.stack.append(Expr(f"{UNARY[name]}{operand.wrap(15)}", 14))
    elif name in ("inc", "dec"):
        operand = frame.pop()
        if operand.text == "/* index */":
            frame.stack.append(operand)
            return i + 1
        if nxt is not None and nxt.name.startswith(("set_loc", "set_arg", "set_var_ref")) \
                and _put_target(frame, nxt) == operand.text:
            frame.stack.append(Expr(
                f"{'++' if name == 'inc' else '--'}{operand.text}", 15))
        elif nxt is not None and nxt.name == "dup" \
                and i + 2 < len(instructions) \
                and instructions[i + 2].name.startswith("put_") \
                and _put_target(frame, instructions[i + 2]) == operand.text:
            # global ++a: get_var a; inc; dup; put_var a
            frame.stack.append(Expr(
                f"{'++' if name == 'inc' else '--'}{operand.text}", 15))
        else:
            frame.stack.append(Expr(
                f"{operand.wrap(15)} {'+' if name == 'inc' else '-'} 1", 12))
    elif name in ("post_inc", "post_dec"):
        operand = frame.pop()
        suffix = "++" if name == "post_inc" else "--"
        # statement form: post_inc; put_X; set_loc <ret>  ->  X++;
        if (
            nxt is not None and nxt.name.startswith("put_")
            and _put_target(frame, nxt) == operand.text
            and i + 2 < len(instructions)
            and (instructions[i + 2].name == "drop"
                 or _put_target(frame, instructions[i + 2]) == "<ret>")
        ):
            frame.statements.append(f"{operand.text}{suffix};")
            i += 2
            if i < len(instructions) and (
                instructions[i].name == "drop"
                or (instructions[i].name.startswith(("set_loc", "put_loc"))
                    and _put_target(frame, instructions[i]) == "<ret>")
            ):
                i += 1
            return i
        frame.stack.append(Expr(f"{operand.wrap(15)}{suffix}", 15))
        frame.stack.append(operand)
    elif name.startswith(("get_arg", "get_loc", "get_var_ref")):
        kind = "arg" if "_arg" in name else "loc" if "_loc" in name else "var_ref"
        if name == "get_loc0_loc1":
            frame.stack.append(Expr(frame.loc_name(0)))
            frame.stack.append(Expr(frame.loc_name(1)))
        else:
            idx = ops[0]
            frame.stack.append(Expr(getattr(frame, f"{kind}_name")(idx)))
    elif name in ("get_var", "get_var_undef"):
        frame.stack.append(Expr(
            str(ops[0]),
            global_eval=(name == "get_var" and str(ops[0]) == "eval"),
            explicit_undef=(str(ops[0]) == "undefined")))
    elif name.startswith(("put_arg", "put_loc", "put_var_ref")) or name in (
        "put_var", "put_var_init",
    ):
        value = frame.pop()
        _emit_put(frame, ins, value)
    elif name.startswith(("set_arg", "set_loc", "set_var_ref")) and name != "set_loc_uninitialized":
        value = frame.pop()
        target = _put_target(frame, ins)
        if target == "<ret>":
            frame.statements.append(f"{value.text};")
        elif value.text.startswith("class "):
            frame.stack.append(value)
        elif target is not None and nxt is not None and nxt.name in (
                "post_inc", "post_dec", "inc", "dec"):
            frame.statements.append(f"{target} = {value.text};")
            frame.stack.append(Expr(target))
        elif value.text == "this" and (
                (name.startswith("set_var_ref")
                 and ops[0] < len(func.closure_vars)
                 and func.closure_vars[ops[0]].is_const)
                or (name.startswith("set_loc")
                    and frame.loc_is_const(ops[0]))):
            # class-name binding initialized to this in a static
            # fields initializer; not a source-level assignment
            frame.stack.append(value)
        elif target is not None and value.text in (
                f"++{target}", f"--{target}"):
            # r = ++a: the set_ is part of the ++ itself
            frame.stack.append(value)
        elif name.startswith("set_loc") and target is not None \
                and ops[0] in frame.pending_decl \
                and ("loc", ops[0]) not in frame.local_declared:
            # let/const declaration whose initializer value is used
            # by the next instruction: emit the declaration, keep
            # the name on the stack for that use
            frame.pending_decl.discard(ops[0])
            frame.local_declared.add(("loc", ops[0]))
            frame.statements.append(
                f"{frame.loc_kind(ops[0])} {target} = {value.text};")
            frame.stack.append(Expr(target))
        elif target is not None:
            frame.stack.append(Expr(f"{target} = {value.text}", prec=3))
        else:
            frame.stack.append(value)
    elif name == "set_loc_uninitialized":
        if frame.loc_name(ops[0]) != "<with>":
            frame.pending_decl.add(ops[0])
    elif name == "check_define_var":
        pass
    elif name == "define_var":
        kind = {0: "var", 64: "var", 128: "const", 130: "let"}.get(ops[1], "var")
        frame.declared[str(ops[0])] = kind
    elif name == "define_func":
        value = frame.pop()
        key = (str(value.func.name), value.func.bytecode) if value.func else None
        if key not in frame.emitted_funcs:
            frame.emitted_funcs.add(key)
            frame.statements.append(value.text.rstrip(";"))
    elif name == "object":
        frame.stack.append(Expr("{}", props=[]))
    elif name == "define_field":
        value, obj = frame.pop(), frame.pop()
        if obj.props is not None:
            key = str(ops[0])
            if obj.text.startswith("[") and key.isdigit():
                idx = int(key)
                while len(obj.props) <= idx:
                    obj.props.append("undefined")
                obj.props[idx] = value.text
                obj.text = "[" + ", ".join(obj.props) + "]"
            else:
                key_text = key if IDENT.match(key) else json.dumps(key)
                obj.props.append(f"{key_text}: {value.text}")
                obj.text = "{" + ", ".join(
                    m for m in obj.props if isinstance(m, str)) + "}"
            frame.stack.append(obj)
        else:
            key = str(ops[0])
            member = f"{obj.wrap(18)}.{key}" if IDENT.match(key) \
                else f"{obj.wrap(18)}[{json.dumps(key)}]"
            frame.statements.append(f"{member} = {value.text};")
            frame.stack.append(obj)
    elif name == "array_from":
        items = frame.pop_n(ops[0])
        frame.stack.append(Expr(
            "[" + ", ".join(e.text for e in items) + "]",
            props=[e.text for e in items]))
    elif name in ("get_field", "get_field2"):
        obj = frame.pop()
        obj_text = f"({obj.text})" if re.fullmatch(r"\d+", obj.text) else obj.wrap(18)
        member = Expr(f"{obj_text}.{ops[0]}", 18)
        if name == "get_field2":
            frame.stack.append(obj)
        frame.stack.append(member)
    elif name == "get_array_el":
        index, obj = frame.pop(), frame.pop()
        frame.stack.append(Expr(f"{obj.wrap(18)}[{index.text}]", 18))
    elif name == "get_length":
        obj = frame.pop()
        frame.stack.append(Expr(f"{obj.wrap(18)}.length", 18))
    elif name == "put_field":
        value, obj = frame.pop(), frame.pop()
        member = f"{obj.wrap(18)}.{ops[0]}"
        if value.text == member:
            pass  # post_inc/dec write-back of the old value
        elif frame.stack and frame.stack[-1].text == value.text and \
                value.text in (f"{member} + 1", f"{member} - 1"):
            # r = ++obj.x: insert2 left a copy of the result below
            frame.pop()
            op = "++" if value.text.endswith("+ 1") else "--"
            frame.stack.append(Expr(f"{op}{member}", 15))
        else:
            frame.statements.append(f"{member} = {value.text};")
    elif name == "put_array_el":
        value, index, obj = frame.pop(), frame.pop(), frame.pop()
        member = f"{obj.wrap(18)}[{index.text}]"
        if value.text == member:
            pass
        elif frame.stack and frame.stack[-1].text == value.text and \
                value.text in (f"{member} + 1", f"{member} - 1"):
            frame.pop()
            op = "++" if value.text.endswith("+ 1") else "--"
            frame.stack.append(Expr(f"{op}{member}", 15))
        else:
            frame.statements.append(f"{member} = {value.text};")
    elif name == "call" or re.fullmatch(r"call[0-3]", name):
        argc = ops[0]
        args = frame.pop_n(argc)
        callee = frame.pop()
        frame.stack.append(Expr(
            f"{_callee_text(callee)}({', '.join(a.text for a in args)})", 18))
    elif name == "call_method":
        args = frame.pop_n(ops[0])
        callee = frame.pop()
        frame.pop()  # this
        frame.stack.append(Expr(
            f"{_callee_text(callee)}({', '.join(a.text for a in args)})",
            18))
    elif name == "perm3":
        c, b, a = frame.pop(), frame.pop(), frame.pop()
        frame.stack.extend([b, a, c])
    elif name == "perm4":
        d, c, b, a = frame.pop(), frame.pop(), frame.pop(), frame.pop()
        frame.stack.extend([c, a, b, d])
    elif name == "rot3l":
        c, b, a = frame.pop(), frame.pop(), frame.pop()
        frame.stack.extend([b, c, a])
    elif name == "rot3r":
        c, b, a = frame.pop(), frame.pop(), frame.pop()
        frame.stack.extend([c, a, b])
    elif name == "dup":
        frame.stack.append(frame.stack[-1] if frame.stack else Expr("/* dup */"))
    elif name == "drop":
        if frame.skip_drops > 0:
            frame.skip_drops -= 1
            return i + 1
        value = frame.pop()
        if value.func is not None and value.text.startswith(
                ("function ", "async function")):
            key = (str(value.func.name), value.func.bytecode)
            if key in frame.emitted_funcs:
                return i + 1
            frame.emitted_funcs.add(key)
            frame.statements.append(value.text)
        elif value.text not in ("/* prototype */", "/* index */"):
            text = f"({value.text})" if value.text.startswith("{") else value.text
            frame.statements.append(f"{text};")
    elif name in ("return", "return_async"):
        value = frame.pop()
        # `return undefined;` compiles to get_var 'undefined'; return,
        # not return_undef -- suppressing it drops an early return in
        # a branch (bug1355 getter).  The synthetic `undefined` opcode
        # before a tail return_async stays suppressed: emitting it
        # recompiles to `return await undefined` in async generators.
        if func.name != "<eval>" and \
                value.text != "/* stack underflow */" and \
                (value.text != "undefined" or value.explicit_undef):
            frame.statements.append(f"return {value.text};")
    elif name == "return_undef":
        if frame.stack and frame.stack[-1].text not in (
                "undefined", "/* stack underflow */"):
            text = frame.pop().text
            if text.startswith("{"):
                text = f"({text})"
            frame.statements.append(f"{text};")
        if func.name != "<eval>":
            frame.statements.append("return;")
    elif name == "await":
        operand = frame.pop()
        frame.stack.append(Expr(f"await {operand.wrap(14)}", 14))
    elif name == "throw":
        frame.statements.append(f"throw {frame.pop().text};")
    elif name == "call_constructor":
        args = frame.pop_n(ops[0])
        frame.pop()  # duplicated constructor
        ctor = frame.pop()
        if ctor.text == "super":
            frame.stack.append(Expr(
                f"super({', '.join(a.text for a in args)})", 18))
        else:
            frame.stack.append(Expr(
                f"new {ctor.wrap(18)}({', '.join(a.text for a in args)})", 18))
    elif name in ("inc_loc", "dec_loc"):
        op = "++" if name == "inc_loc" else "--"
        statements.append(f"{frame.loc_name(ops[0])}{op};")
    elif name == "add_loc":
        statements.append(f"{frame.loc_name(ops[0])} += {frame.pop().text};")
    elif name == "nip":
        top = frame.pop(); frame.pop(); frame.stack.append(top)
    elif name == "nip1":
        a, b = frame.pop(), frame.pop(); frame.pop()
        frame.stack.extend([b, a])
    elif name in ("insert2", "insert3", "insert4"):
        n = int(name[-1])
        items = frame.pop_n(n)
        frame.stack.append(items[-1])
        frame.stack.extend(items)
    elif name == "typeof_is_undefined":
        frame.stack.append(Expr(
            f"typeof {frame.pop().text} === \"undefined\"", 9))
    elif name == "get_super":
        frame.pop()
        frame.stack.append(Expr("super"))
    elif name == "get_super_value":
        key = frame.pop(); frame.pop(); frame.pop()
        frame.stack.append(Expr(_super_member(key), 18))
    elif name == "put_super_value":
        # this obj prop value -> (assignment result was insert4'd below)
        value = frame.pop(); key = frame.pop()
        frame.pop(); frame.pop()
        if frame.stack and frame.stack[-1].text == value.text:
            frame.pop()
        frame.stack.append(Expr(
            f"{_super_member(key)} = {value.text}", 2))
    elif name == "import":
        frame.pop()
        frame.stack.append(Expr(f"import({frame.pop().text})"))
    elif name == "eval":
        # stack: callee, args... (ops[0] is the argument count)
        args = frame.pop_n(ops[0] if ops else 1)
        callee = frame.pop()
        frame.stack.append(Expr(
            f"{callee.text}({', '.join(a.text for a in args)})", 18))
    elif name == "apply_eval":
        # stack: callee, argument array (direct eval with spread)
        args = frame.pop()
        callee = frame.pop()
        if args.props is not None and len(args.props) == 1 \
                and args.props[0].startswith("..."):
            frame.stack.append(Expr(f"{callee.text}({args.props[0]})", 18))
        else:
            frame.stack.append(Expr(f"{callee.text}(...{args.text})", 18))
    elif name == "iterator_close":
        frame.pop_n(3)
    elif name == "using_check" and i + 2 < len(instructions) \
            and instructions[i + 1].name.startswith("put_loc") \
            and instructions[i + 2].name.startswith("put_loc"):
        # init; using_check hint; put_loc <using_dispose>; put_loc x
        init = frame.pop()
        target_idx = instructions[i + 2].operands[0]
        target = frame.loc_name(target_idx)
        frame.local_declared.add(("loc", target_idx))
        await_kw = "await " if ops and ops[0] == 1 else ""
        statements.append(f"{await_kw}using {target} = {init.text};")
        return i + 3
    elif name.startswith("using_"):
        # explicit resource management: keep stack shape, drop semantics
        pops = {"using_dispose_init": 0, "using_dispose": 1,
                "using_dispose_async": 0, "using_dispose_merge": 2,
                "using_dispose_end": 1, "using_check": 1}.get(name, 0)
        pushes = {"using_dispose_init": 1, "using_dispose": 1,
                  "using_dispose_async": 1, "using_dispose_merge": 1,
                  "using_dispose_end": 0, "using_check": 2}.get(name, 0)
        kept = frame.pop_n(pops)
        for k in range(pushes):
            frame.stack.append(kept[k] if k < len(kept)
                               else Expr("undefined"))
    elif name == "private_symbol":
        frame.stack.append(Expr(f"#{ops[0]}"))
    elif name in ("get_private_field", "put_private_field"):
        symbol = frame.pop(); obj = frame.pop()
        if name == "get_private_field":
            frame.stack.append(Expr(f"{obj.text}.{symbol.text}"))
        else:
            value = frame.pop()
            statements.append(f"{obj.text}.{symbol.text} = {value.text};")
    elif name == "define_private_field":
        value = frame.pop(); symbol = frame.pop(); obj = frame.pop()
        statements.append(f"{obj.text}.{symbol.text} = {value.text};")
        frame.stack.append(obj)
    elif name == "private_in":
        obj = frame.pop(); symbol = frame.pop()
        frame.stack.append(Expr(f"{symbol.text} in {obj.text}", 10))
    elif name == "define_method_computed":
        method = frame.pop(); key = frame.pop(); obj = frame.pop()
        if obj.props is not None:
            parts = _method_parts(method.text)
            if parts is not None:
                prefix, params, body = parts
                kind = ops[0] & 3 if ops else 0
                if kind == 1:
                    prefix = "get "
                elif kind == 2:
                    prefix = "set "
                member = f"{prefix}[{key.text}]{params} {body}"
            else:
                member = f"[{key.text}]: {method.text}"
            if obj.text.startswith("class "):
                obj.props.insert(len(obj.props) - 1, "static " + member)
            elif obj.text == "/* prototype */":
                obj.props.insert(len(obj.props) - 1, member)
            else:
                obj.props.append(member)
            if obj.text == "/* prototype */" or \
                    obj.text.startswith("class "):
                _refresh_class_text(frame, obj)
            elif obj.text.startswith("{"):
                obj.text = "{" + ", ".join(
                    m for m in obj.props if isinstance(m, str)) + "}"
            frame.stack.append(obj)
        else:
            frame.stack.append(Expr(
                f"Object.defineProperty({obj.text}, {key.text}, "
                f"{{ value: {method.text} }})"))
    elif name == "get_ref_value":
        # obj, atom -> obj, atom, value
        atom = frame.pop()
        obj = frame.pop()
        frame.stack.append(obj)
        frame.stack.append(atom)
        frame.stack.append(Expr(atom.ref_name or atom.text))
    elif name == "put_ref_value":
        # obj, atom, value -> ; an insert3 copy below the ref is
        # the assignment result, a post-inc/dec marker below it is
        # the old value and this store is its write-back
        value = frame.pop()
        atom = frame.pop()
        frame.pop()  # ref object
        target = atom.ref_name or atom.text
        below = frame.stack[-1] if frame.stack else None
        if below is not None and value.text == target \
                and below.text in (f"{target}++", f"{target}--"):
            pass
        elif below is not None and below.text == value.text \
                and i > 0 and instructions[i - 1].name == "insert3":
            if value.text == f"{target} + 1":
                frame.stack[-1] = Expr(f"++{target}", 15)
            elif value.text == f"{target} - 1":
                frame.stack[-1] = Expr(f"--{target}", 15)
            else:
                frame.stack[-1] = Expr(f"{target} = {value.text}", 2)
        elif value.text == target and below is not None \
                and below.text in (f"{target} + 1", f"{target} - 1"):
            pass  # unreachable in practice; keep stack honest
        else:
            frame.statements.append(
                f"{atom.ref_decl}{target} = {value.text};")
    elif name == "set_name_computed":
        pass  # key, func stay on stack
    elif name in ("get_array_el2", "to_propkey2"):
        key = frame.pop(); obj = frame.pop()
        frame.stack.append(obj)
        if name == "get_array_el2":
            # obj prop -> obj value (2 in, 2 out)
            frame.stack.append(Expr(f"{obj.text}[{key.text}]", 18))
        else:
            frame.stack.append(key)
    elif name in ("check_object", "set_home_object"):
        pass
    elif name == "dup2":
        frame.stack.extend(frame.stack[-2:])
    elif name == "dup3":
        frame.stack.extend(frame.stack[-3:])
    elif name == "typeof_is_function":
        frame.stack.append(Expr(
            f"typeof {frame.pop().text} === \"function\"", 9))
    elif name == "throw_error":
        frame.stack.append(Expr(f"/* throw_error {ops[0]} */"))
    elif name == "is_null":
        frame.stack.append(Expr(f"{frame.pop().text} === null", 9))
    elif name == "delete":
        key, obj = frame.pop(), frame.pop()
        frame.stack.append(Expr(f"delete {obj.text}[{key.text}]", 14))
    elif name == "delete_var":
        frame.stack.append(Expr(f"delete {ops[0]}", 14))
    elif name in ("tail_call", "tail_call_method"):
        # stack: func, [this], args...; behaves as return func(args)
        argc = ops[0] if ops else 0
        args = [frame.pop() for _ in range(argc)][::-1]
        if name == "tail_call_method":
            func = frame.pop()
            frame.pop()  # this
            call = f"{func.text}({', '.join(a.text for a in args)})"
        else:
            func = frame.pop()
            call = f"{_callee_text(func)}({', '.join(a.text for a in args)})"
        statements.append(f"return {call};")
    elif name == "special_object":
        special = {0: "arguments", 1: "arguments",
                   2: str(func.name) if func.name else "/* this_func */",
                   3: "new.target", 6: "import.meta",
                   7: "Object.create(null)"}.get(
                       ops[0] if ops else -1, "/* special_object */")
        frame.stack.append(Expr(special))
    elif name == "to_propkey":
        if frame.stack:
            frame.stack[-1].template = True
    elif name in ("to_object", "set_name"):
        pass  # identity for source recovery
    elif name == "is_undefined":
        operand = frame.pop()
        frame.stack.append(Expr(f"{operand.wrap(10)} === undefined", 9))
    elif name == "is_undefined_or_null":
        operand = frame.pop()
        frame.stack.append(Expr(f"{operand.wrap(10)} == null", 9))
    elif name == "copy_data_properties":
        frame.pop()  # exclude list
        src = frame.pop()
        obj = frame.stack[-1] if frame.stack else Expr("{}")
        if obj.props is not None:
            obj.props.append(f"...{src.text}")
            obj.text = "{" + ", ".join(
                m for m in obj.props if isinstance(m, str)) + "}"
        frame.skip_drops += 2
    elif name == "append":
        src = frame.pop()
        index = frame.pop()
        arr = frame.pop()
        if arr.props is not None:
            arr.props.append(f"...{src.text}")
            arr.text = "[" + ", ".join(arr.props) + "]"
        frame.stack.append(arr)
        frame.stack.append(Expr("/* index */"))
    elif name == "define_array_el":
        value = frame.pop()
        index = frame.pop()
        arr = frame.pop()
        if arr.props is not None:
            arr.props.append(value.text)
            arr.text = "[" + ", ".join(arr.props) + "]"
        frame.stack.append(arr)
        frame.stack.append(Expr("/* index */"))
    elif name == "perm3":
        pass
    elif name == "apply":
        args = frame.pop()
        frame.pop()  # this
        callee = frame.pop()
        if args.props is not None and len(args.props) == 1 \
                and args.props[0].startswith("..."):
            frame.stack.append(Expr(
                f"{_callee_text(callee)}({args.props[0]})", 18))
        else:
            frame.stack.append(Expr(
                f"{_callee_text(callee)}(...{args.text})", 18))
    elif name in ("close_loc", "check_ctor", "initial_yield",
                  "nip_catch", "gosub", "ret"):
        pass
    elif name == "init_ctor":
        frame.stack.append(Expr("this"))
    elif name == "swap":
        if len(frame.stack) >= 2:
            frame.stack[-1], frame.stack[-2] = frame.stack[-2], frame.stack[-1]
    elif name == "define_class":
        ctor = frame.pop()
        superclass = frame.pop()
        members = []
        if ctor.func is not None:
            body = _function_source(ctor.func, resolve_atom, indent + 1)
            body = [b.strip() for b in body
                    if b.strip() not in ("return this;", "return;")]
            if body:
                args = ", ".join(
                    str(ctor.func.vardefs[k].name)
                    for k in range(ctor.func.arg_count))
                members.append(
                    f"constructor({args}) {{\n"
                    + "\n".join("  " + b for b in body) + "\n}")
        extends = "" if superclass.text == "undefined" \
            else f" extends {superclass.text}"
        cls = Expr(f"class {ops[0]}{extends} {{}}", props=members)
        cls.props.append(("__extends__", extends, str(ops[0])))
        frame.stack.append(cls)
        frame.stack.append(Expr("/* prototype */", props=cls.props))
    elif name == "define_method":
        method = frame.pop()
        proto = frame.pop()
        text = method.text
        if " => " in text:
            params, _, rest = text.partition(" => ")
            async_prefix = ""
            if params.startswith("async "):
                async_prefix, params = "async ", params[6:]
            if rest.startswith("{"):
                text = f"{async_prefix}{ops[0]}{params} {rest}"
            else:
                text = f"{async_prefix}{ops[0]}{params} {{ return {rest}; }}"
        for prefix in ("async function*", "async function", "function*",
                       "function"):
            if text.startswith(prefix):
                rest = text[len(prefix):].lstrip()
                if rest.startswith("("):
                    kind = {"async function": "async ",
                            "function*": "*",
                            "async function*": "async *"}.get(prefix, "")
                    text = f"{kind}{ops[0]}{rest}"
                break
        if ops[1] == 1:
            text = "get " + text
        elif ops[1] == 2:
            text = "set " + text
        if proto.text.startswith("class "):
            text = "static " + text
            if proto.props is not None:
                proto.props.insert(len(proto.props) - 1, text)
                _refresh_class_text(frame, proto)
        elif proto.text.startswith("{") and proto.props is not None:
            proto.props.append(text)
            proto.text = "{" + ", ".join(
                m for m in proto.props if isinstance(m, str)) + "}"
        elif proto.props is not None:
            proto.props.insert(len(proto.props) - 1, text)
            _refresh_class_text(frame, proto)
        frame.stack.append(proto)
    else:
        # unsupported: keep stack shape honest
        frame.pop_n(ins.n_pop)
        for _ in range(ins.n_push):
            frame.stack.append(Expr(f"/* {name} */"))
        frame.statements.append(f"/* unsupported: {name} */")
    return i + 1


def _refresh_class_text(frame, proto):
    candidates = list(frame.stack)
    if proto.text.startswith("class "):
        candidates.append(proto)
    for expr in candidates:
        if expr.props is proto.props and expr.text.startswith("class "):
            members = [m for m in proto.props if isinstance(m, str)]
            meta = [m for m in proto.props if isinstance(m, tuple)][0]
            _, extends, class_name = meta
            if members:
                expr.text = (
                    f"class {class_name}{extends} {{\n"
                    + "\n".join("  " + m.replace("\n", "\n  ")
                                for m in members)
                    + "\n}"
                )
            break


def _put_target(frame: _Frame, ins) -> str | None:
    name, ops = ins.name, ins.operands
    if name.startswith(("put_arg", "set_arg")):
        return frame.arg_name(ops[0])
    if name.startswith(("put_loc", "set_loc")):
        return frame.loc_name(ops[0])
    if name.startswith(("put_var_ref", "set_var_ref")):
        return frame.var_ref_name(ops[0])
    if name in ("put_var", "put_var_init"):
        return str(ops[0])
    return None


def _emit_put(frame: _Frame, ins, value: Expr) -> None:
    name, ops = ins.name, ins.operands
    target = _put_target(frame, ins)
    if target is None:
        frame.statements.append(f"/* {name} */ {value.text};")
        return
    if target == "<ret>":
        if value.text != "undefined":
            text = f"({value.text})" if value.text.startswith("{") else value.text
            frame.statements.append(f"{text};")
        return
    if target == "<class_fields_init>" and value.func is not None:
        body = _function_source(value.func, frame.resolve_atom, 0)
        fields = []
        for line in body:
            text = line.strip()
            if text.startswith("this."):
                fields.append(text[5:])
            elif text.startswith("this["):
                fields.append(text[4:])
        for expr in frame.stack:
            if expr.text.startswith("class ") and expr.props is not None:
                for field in fields:
                    expr.props.insert(len(expr.props) - 1, field)
                _refresh_class_text(frame, expr)
                break
        return
    if target in ("this", "arguments") or target == value.text:
        return
    if target.startswith(("<", "#")) or "." in target:
        return
    if value.text.startswith("function ") and name.startswith("put_var_ref") \
            and target in frame.declared:
        frame.statements.append(value.text)
        return
    if name.startswith("put_var_ref") and target in frame.declared \
            and target not in frame.local_declared:
        frame.local_declared.add(target)
        if frame.declared[target] == "var" and value.func is not None \
                and str(value.func.name) == target \
                and value.text.startswith(
                    ("function ", "function* ", "async function")):
            # a function declaration stored into its var-like binding
            frame.statements.append(value.text.rstrip(";"))
            return
        frame.statements.append(
            f"{frame.declared[target]} {target} = {value.text};")
        return
    if value.text.startswith("class ") and name == "put_var_init":
        frame.statements.append(value.text)
        return
    if name == "put_var_init":
        kind = frame.declared.get(target, "let")
        frame.statements.append(f"{kind} {target} = {value.text};")
        return
    if name == "put_var" and frame.declared.get(target) == "var" \
            and target not in frame.local_declared:
        frame.local_declared.add(target)
        frame.statements.append(f"var {target} = {value.text};")
        return
    if value.func is not None:
        frame.emitted_funcs.add((str(value.func.name), value.func.bytecode))
    if name.startswith("put_loc") and ("loc", ops[0]) not in frame.local_declared:
        # first store to a local is its declaration in practice;
        # same name in a later block is a different local slot
        kind = frame.loc_kind(ops[0])
        frame.local_declared.add(("loc", ops[0]))
        frame.pending_decl.discard(ops[0])
        if value.func is not None \
                and (kind == "var" or frame.loc_var_kind(ops[0]) == 1) \
                and value.text.startswith(
                    ("function ", "function* ", "async function")) \
                and (str(value.func.name) == target
                     or target.startswith(str(value.func.name) + "$")):
            # function declaration stored into its local (var-like,
            # or block-scoped with var_kind 1); a let/const assigned
            # a same-named function expression keeps its declaration
            # below instead.  A shadow-renamed target renames the
            # declaration too, or the next round trip renames back.
            text = re.sub(
                rf"^((?:async )?function\*? ){re.escape(str(value.func.name))}\(",
                rf"\g<1>{target}(", value.text.rstrip(";"), count=1)
            frame.statements.append(text)
            return
        frame.statements.append(f"{kind} {target} = {value.text};")
        return
    frame.statements.append(f"{target} = {value.text};")


def _function_expr(func: Function, resolve_atom, indent: int) -> str:
    defaults, rest_idx, _, patterns = _param_info(func, resolve_atom)
    args = []
    seen_args = set()
    for idx in range(func.arg_count):
        name = patterns.get(idx) or (
            str(func.vardefs[idx].name)
            if idx < len(func.vardefs)
            and func.vardefs[idx].name is not None
            else f"arg{idx}")
        if name in seen_args and name != "None" and idx not in patterns:
            n = 2
            while f"{name}${n}" in seen_args:
                n += 1
            name = f"{name}${n}"
        seen_args.add(name)
        if idx == rest_idx:
            name = "..." + name
        elif idx in defaults:
            name = f"{name} = {defaults[idx]}"
        args.append(name)
    if rest_idx is not None and rest_idx >= func.arg_count:
        # rest destructuring pattern lives outside arg_count
        args.append("..." + patterns.get(rest_idx, f"arg{rest_idx}"))
    kind = func.func_kind
    body = _function_source(func, resolve_atom, indent + 1)
    pad = "  " * indent
    # arrow functions have no prototype; named declarations do
    is_arrow = (
        func.name is None and not (func.flags & 1)
        and kind in ("normal", "async")
    )
    if is_arrow:
        prefix = "async " if kind == "async" else ""
        params = f"({', '.join(args)})"
        stripped = [b.strip() for b in body]
        if len(stripped) == 1 and stripped[0].startswith("return ") \
                and stripped[0].endswith(";"):
            expr = stripped[0][7:-1]
            if expr.startswith("{"):
                expr = f"({expr})"
            return f"{prefix}{params} => {expr}"
        if not body:
            return f"{prefix}{params} => {{}}"
        return (
            f"{prefix}{params} => {{\n"
            + "\n".join(body)
            + f"\n{pad}}}"
        )
    prefix = {"async": "async function", "generator": "function*",
              "async_generator": "async function*"}.get(kind, "function")
    name = "" if func.name in (None, "<eval>") else f" {func.name}"
    if not body:
        return f"{prefix}{name}({', '.join(args)}) {{}}"
    return (
        f"{prefix}{name}({', '.join(args)}) {{\n"
        + "\n".join(body)
        + f"\n{pad}}}"
    )


def decompile(root, resolve_atom) -> str:
    if isinstance(root, Module):
        lines = []
        for var_idx, import_name, req_idx in root.imports:
            local = (str(root.func.closure_vars[var_idx].name)
                     if var_idx < len(root.func.closure_vars)
                     else str(import_name))
            source = json.dumps(str(root.requested[req_idx]))
            if str(import_name) == "*":
                lines.append(f"import * as {local} from {source};")
            elif str(import_name) == "default":
                lines.append(f"import {local} from {source};")
            elif local != str(import_name):
                imported = (str(import_name) if IDENT.match(str(import_name))
                            else json.dumps(str(import_name)))
                lines.append(
                    f"import {{ {imported} as {local} }} from {source};")
            else:
                lines.append(f"import {{ {import_name} }} from {source};")
        exported_names = [str(e[-1]) for e in root.exports]
        import_idx = {var_idx for var_idx, _, _ in root.imports}
        declared = {
            str(cv.name): ("const" if cv.is_const
                           else "let" if cv.is_lexical else "var")
            for idx, cv in enumerate(root.func.closure_vars)
            if idx not in import_idx
            and not str(cv.name).startswith("<")
        }
        lines.extend(_function_source(root.func, resolve_atom, 0,
                                      exports=exported_names,
                                      declared=declared))
        exported = []
        for entry in root.exports:
            if entry[0] == "indirect":
                _, req_idx, import_name, export_name = entry
                source = json.dumps(str(root.requested[req_idx]))
                if str(import_name) == str(export_name):
                    lines.append(
                        f"export {{ {import_name} }} from {source};")
                else:
                    lines.append(
                        f"export {{ {import_name} as {export_name} }} "
                        f"from {source};")
                continue
            name = str(entry[-1])
            if entry[0] == "local" and entry[1] < len(root.func.closure_vars):
                local = str(root.func.closure_vars[entry[1]].name)
                if local == name:
                    exported.append(name)
                elif IDENT.match(name):
                    exported.append(f"{local} as {name}")
                else:
                    exported.append(f"{local} as {json.dumps(name)}")
            elif IDENT.match(name):
                exported.append(name)
        if exported:
            lines.append(f"export {{ {', '.join(exported)} }};")
        return "\n".join(lines)
    if isinstance(root, Function):
        if root.name == "<eval>":
            return "\n".join(_function_source(root, resolve_atom, 0))
        return _function_expr(root, resolve_atom, 0)
    return literal(root).text
