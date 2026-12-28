import unittest

from corpus_data import SAMPLES
from quickjs_ng_decompiler.decompiler import decompile
from quickjs_ng_decompiler.parser import Reader, parse

BAD_MARKERS = ("unsupported:", "stack underflow", "/* goto")


class TestCorpus(unittest.TestCase):
    def test_samples_decompile_cleanly(self):
        for name, data in SAMPLES.items():
            with self.subTest(sample=name):
                parsed = parse(data)
                self.assertTrue(parsed.checksum_ok)
                reader = Reader(data)
                reader.atoms = parsed.atoms
                source = decompile(parsed.root, reader.resolve_atom_index)
                for marker in BAD_MARKERS:
                    self.assertNotIn(marker, source)


if __name__ == "__main__":
    unittest.main()
