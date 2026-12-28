"""Tests against a real qjsc sample (tests/samples/add.js, stripped).

The bytecode is embedded as hex so the repo stays text-only.
Regenerate: qjsc -b -C -s -s -o add-stripped.qbc tests/samples/add.js
"""

import unittest

from quickjs_ng_decompiler.disasm import disassemble
from quickjs_ng_decompiler.parser import Function, ParseError, Reader, parse

SAMPLE = bytes.fromhex(
    '1e62ce395408010261010262010c726573756c74010a6772656574010c68656c\n6c6f20011668656c6c6f20776f726c64010a7072696e7401107a656c79746875\n720c000200a801000100040000023701aa010000000c430200de010201020200\n00000d03c009000100c209000100c409010030600000d7d89ccf610000bc9928\n0c430200c60901000102000000110174000100d7f0090464020000d79c280465\n020000283e6f000000403e6302000040c5003f6f00000000c5013f6302000000\n3866020000386f000000bbbcf638630200000467020000f5f6d328'
)


class TestParse(unittest.TestCase):
    def test_header_and_checksum(self):
        parsed = parse(SAMPLE)
        self.assertEqual(parsed.version, 30)
        self.assertTrue(parsed.checksum_ok)
        self.assertIn("greet", parsed.atoms)

    def test_root_function(self):
        root = parse(SAMPLE).root
        self.assertIsInstance(root, Function)
        names = [c.name for c in root.cpool]
        self.assertEqual(names, ["add", "greet"])

    def test_add_disassembly(self):
        parsed = parse(SAMPLE)
        reader = Reader(SAMPLE)
        reader.atoms = parsed.atoms
        add = parsed.root.cpool[0]
        ops = [i.name for i in disassemble(add, reader.resolve_atom_index)]
        self.assertEqual(
            ops,
            ["set_loc_uninitialized", "get_arg0", "get_arg1", "add",
             "put_loc0", "get_loc_check", "push_2", "mul", "return"],
        )

    def test_jump_target(self):
        parsed = parse(SAMPLE)
        reader = Reader(SAMPLE)
        reader.atoms = parsed.atoms
        greet = parsed.root.cpool[1]
        ins = disassemble(greet, reader.resolve_atom_index)
        jump = next(i for i in ins if i.name == "if_false8")
        self.assertEqual(jump.operands[0], 0x0B)

    def test_bad_version(self):
        with self.assertRaises(ParseError):
            parse(bytes([99]) + SAMPLE[1:])


if __name__ == "__main__":
    unittest.main()


class TestDecompile(unittest.TestCase):
    def test_straight_line_recovery(self):
        from quickjs_ng_decompiler.decompiler import decompile

        parsed = parse(SAMPLE)
        reader = Reader(SAMPLE)
        reader.atoms = parsed.atoms
        source = decompile(parsed.root, reader.resolve_atom_index)
        self.assertIn("function add(a, b) {", source)
        self.assertIn("const result = a + b;", source)
        self.assertIn("return result * 2;", source)
        self.assertIn('print(add(1, 2), greet("zelythur"));', source)

    def test_if_recovery(self):
        from quickjs_ng_decompiler.decompiler import decompile

        parsed = parse(SAMPLE)
        reader = Reader(SAMPLE)
        reader.atoms = parsed.atoms
        source = decompile(parsed.root, reader.resolve_atom_index)
        self.assertIn("if (name) {", source)
        self.assertNotIn("unsupported", source)
