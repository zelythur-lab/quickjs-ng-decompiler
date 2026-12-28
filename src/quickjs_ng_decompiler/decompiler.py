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
from .parser import Function, Module, RegExp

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
    props: list | None = None  # object literal under construction

    def wrap(self, min_prec: int) -> str:
        return f"({self.text})" if self.prec < min_prec else self.text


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

    def pop(self) -> Expr:
        return self.stack.pop() if self.stack else Expr("/* stack underflow */")

    def pop_n(self, n: int) -> list:
        items = [self.pop() for _ in range(n)]
        return items[::-1]

    def arg_name(self, idx: int) -> str:
        if idx < len(self.func.vardefs):
            return str(self.func.vardefs[idx].name)
        return f"arg{idx}"

    def loc_name(self, idx: int) -> str:
        vd_idx = self.func.arg_count + idx
        if vd_idx < len(self.func.vardefs):
            return str(self.func.vardefs[vd_idx].name)
        return f"loc{idx}"

    def loc_is_const(self, idx: int) -> bool:
        vd_idx = self.func.arg_count + idx
        return vd_idx < len(self.func.vardefs) and self.func.vardefs[vd_idx].is_const

    def var_ref_name(self, idx: int) -> str:
        if idx < len(self.func.closure_vars):
            return str(self.func.closure_vars[idx].name)
        return f"var_ref{idx}"


def _function_source(func: Function, resolve_atom, indent: int) -> list[str]:
    pad = "  " * indent
    frame = _Frame(func, resolve_atom)
    instructions = disassemble(func, resolve_atom)
    i = 0
    while i < len(instructions):
        ins = instructions[i]
        name, ops = ins.name, ins.operands
        nxt = instructions[i + 1] if i + 1 < len(instructions) else None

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
                frame.statements.append(f"{target} = {value.text};")
                i += 3
                continue

        if name.startswith("push_") and name[5:].isdigit():
            frame.stack.append(Expr(name[5:]))
        elif name in ("push_i8", "push_i16", "push_i32"):
            frame.stack.append(Expr(str(ops[0])))
        elif name in ("push_const", "push_const8", "fclosure", "fclosure8"):
            const = func.cpool[ops[0]] if ops[0] < len(func.cpool) else None
            if isinstance(const, Function):
                frame.stack.append(Expr(
                    _function_expr(const, resolve_atom, indent), prec=3))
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
            # ** is right-associative and rejects unary left operand
            left_min = prec + 1 if name == "pow" else prec
            frame.stack.append(Expr(
                f"{left.wrap(left_min)} {op} {right.wrap(prec + 1)}", prec))
        elif name in UNARY:
            operand = frame.pop()
            frame.stack.append(Expr(f"{UNARY[name]}{operand.wrap(15)}", 15))
        elif name in ("inc", "dec"):
            operand = frame.pop()
            frame.stack.append(Expr(
                f"{operand.wrap(15)}{'++' if name == 'inc' else '--'}", 15))
        elif name in ("post_inc", "post_dec"):
            operand = frame.pop()
            suffix = "++" if name == "post_inc" else "--"
            # statement form: post_inc; put_X; set_loc <ret>  ->  X++;
            if (
                nxt is not None and nxt.name.startswith("put_")
                and _put_target(frame, nxt) == operand.text
            ):
                frame.statements.append(f"{operand.text}{suffix};")
                i += 2
                if i < len(instructions) and instructions[i].name.startswith(
                    ("set_loc", "put_loc")
                ) and _put_target(frame, instructions[i]) == "<ret>":
                    i += 1
                continue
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
            frame.stack.append(Expr(str(ops[0])))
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
            elif target is not None:
                frame.stack.append(Expr(f"{target} = {value.text}", prec=3))
            else:
                frame.stack.append(value)
        elif name == "set_loc_uninitialized":
            pass
        elif name == "check_define_var":
            pass
        elif name == "define_var":
            kind = {0: "var", 64: "var", 128: "const", 130: "let"}.get(ops[1], "var")
            frame.declared[str(ops[0])] = kind
        elif name == "define_func":
            value = frame.pop()
            frame.statements.append(value.text.rstrip(";"))
        elif name == "object":
            frame.stack.append(Expr("{}", props=[]))
        elif name == "define_field":
            value, obj = frame.pop(), frame.pop()
            if obj.props is not None:
                key = str(ops[0])
                key_text = key if IDENT.match(key) else json.dumps(key)
                obj.props.append(f"{key_text}: {value.text}")
                obj.text = "{" + ", ".join(obj.props) + "}"
                frame.stack.append(obj)
            else:
                frame.stack.append(Expr(f"/* define_field {ops[0]} */"))
        elif name == "array_from":
            items = frame.pop_n(ops[0])
            frame.stack.append(Expr(
                "[" + ", ".join(e.text for e in items) + "]"))
        elif name in ("get_field", "get_field2"):
            obj = frame.pop()
            member = Expr(f"{obj.wrap(18)}.{ops[0]}", 18)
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
            frame.statements.append(f"{obj.wrap(18)}.{ops[0]} = {value.text};")
        elif name == "put_array_el":
            value, index, obj = frame.pop(), frame.pop(), frame.pop()
            frame.statements.append(
                f"{obj.wrap(18)}[{index.text}] = {value.text};")
        elif name == "call" or re.fullmatch(r"call[0-3]", name):
            argc = ops[0]
            args = frame.pop_n(argc)
            callee = frame.pop()
            frame.stack.append(Expr(
                f"{callee.wrap(18)}({', '.join(a.text for a in args)})", 18))
        elif name == "call_method":
            args = frame.pop_n(ops[0])
            callee = frame.pop()
            frame.pop()  # this
            frame.stack.append(Expr(
                f"{callee.wrap(18)}({', '.join(a.text for a in args)})", 18))
        elif name == "dup":
            frame.stack.append(frame.stack[-1] if frame.stack else Expr("/* dup */"))
        elif name == "drop":
            value = frame.pop()
            frame.statements.append(f"{value.text};")
        elif name == "return":
            value = frame.pop()
            if func.name != "<eval>":
                frame.statements.append(f"return {value.text};")
        elif name in ("return_undef", "return_async"):
            if func.name != "<eval>":
                frame.statements.append("return;")
        elif name == "await":
            operand = frame.pop()
            frame.stack.append(Expr(f"await {operand.wrap(14)}", 14))
        elif name == "throw":
            frame.statements.append(f"throw {frame.pop().text};")
        else:
            # unsupported in v0.2 (jumps land here): keep stack shape honest
            frame.pop_n(ins.n_pop)
            for _ in range(ins.n_push):
                frame.stack.append(Expr(f"/* {name} */"))
            frame.statements.append(f"/* unsupported: {name} */")
        i += 1

    return [pad + stmt for stmt in frame.statements]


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
        frame.statements.append(f"{value.text};")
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
    if name.startswith("put_loc") and target not in frame.local_declared:
        # first store to a local is its declaration in practice
        kind = "const" if frame.loc_is_const(ops[0]) else "let"
        frame.local_declared.add(target)
        # function declarations arrive via define_func, not put_loc
        if not value.text.startswith("function "):
            frame.statements.append(f"{kind} {target} = {value.text};")
            return
    frame.statements.append(f"{target} = {value.text};")


def _function_expr(func: Function, resolve_atom, indent: int) -> str:
    args = []
    for idx in range(func.arg_count):
        name = str(func.vardefs[idx].name) if idx < len(func.vardefs) else f"arg{idx}"
        args.append(name)
    kind = func.func_kind
    prefix = {"async": "async function", "generator": "function*",
              "async_generator": "async function*"}.get(kind, "function")
    name = "" if func.name in (None, "<eval>") else f" {func.name}"
    body = _function_source(func, resolve_atom, indent + 1)
    pad = "  " * indent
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
            lines.append(
                f"import {{ {import_name} }} from {json.dumps(str(root.requested[req_idx]))};"
            )
        lines.extend(_function_source(root.func, resolve_atom, 0))
        exported = [str(e[-1]) for e in root.exports]
        if exported:
            lines.append(f"export {{ {', '.join(exported)} }};")
        return "\n".join(lines)
    if isinstance(root, Function):
        if root.name == "<eval>":
            return "\n".join(_function_source(root, resolve_atom, 0))
        return _function_expr(root, resolve_atom, 0)
    return literal(root).text
