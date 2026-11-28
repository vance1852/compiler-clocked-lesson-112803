"""验证交接工具识别目录和源码原位变化。"""

import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from source_bundle import read_bundle


class BundleTests(unittest.TestCase):
    def test_reads_original(self):
        source, records = read_bundle("samples")
        self.assertEqual(source.encode("utf-8"), Path("samples/lesson.txt").read_bytes())
        self.assertEqual(records, json.loads(Path("samples/records.json").read_bytes()))

    def test_rejects_changed_source(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "samples"
            shutil.copytree("samples", target)
            source = target / "lesson.txt"
            source.write_bytes(source.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "lesson.txt"):
                read_bundle(target)
