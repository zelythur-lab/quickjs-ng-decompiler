"""Regenerate opcodes.py / atoms.py from a QuickJS-NG checkout.

Usage: python3 tools/gen_tables.py /path/to/quickjs-ng
"""

import re
import sys
from pathlib import Path

src = Path(sys.argv[1])
out = Path(__file__).parent.parent / "src" / "quickjs_ng_decompiler"

ops = []
for line in (src / "quickjs-opcode.h").read_text().splitlines():
    m = re.match(r"\s*DEF\(\s*([a-z0-9_]+),\s*(\d+),\s*(\d+),\s*(\d+),\s*([a-z0-9_]+)\)", line)
    if m:
        ops.append(m.groups())

atoms = []
for line in (src / "quickjs-atom.h").read_text().splitlines():
    m = re.match(r'DEF\(([A-Za-z0-9_]+),\s*"(.*)"\)', line.strip())
    if m:
        atoms.append(m.group(2))

with open(out / "opcodes.py", "w") as f:
    f.write('"""Opcode table generated from QuickJS-NG quickjs-opcode.h (MIT).\n\n'
            'Regenerate with tools/gen_tables.py.\n"""\n\n')
    f.write("# (name, size, n_pop, n_push, operand_format)\nOPCODES = [\n")
    for name, size, n_pop, n_push, fmt in ops:
        f.write(f"    ({name!r}, {size}, {n_pop}, {n_push}, {fmt!r}),\n")
    f.write("]\n")

with open(out / "atoms.py", "w") as f:
    f.write('"""Predefined atom names generated from QuickJS-NG quickjs-atom.h (MIT).\n\n'
            'Atom id 0 is JS_ATOM_NULL; predefined atoms start at 1.\n"""\n\n')
    f.write("PREDEFINED_ATOMS = [\n    None,\n")
    for atom in atoms:
        f.write(f"    {atom!r},\n")
    f.write("]\n\nFIRST_CUSTOM_ATOM = len(PREDEFINED_ATOMS)\n")

print(f"{len(ops)} opcodes, {len(atoms)} predefined atoms")
