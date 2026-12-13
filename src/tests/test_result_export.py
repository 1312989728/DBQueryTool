import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.result_export import write_csv, write_excel


class ResultExportTests(unittest.TestCase):
    def test_file_export_runs_when_gui_imports_are_forbidden(self):
        script = """
import builtins
import csv
import tempfile
from pathlib import Path

original_import = builtins.__import__
def headless_import(name, *args, **kwargs):
    if name.split('.')[0] in {'PySide6', 'ui'}:
        raise ImportError('GUI dependency forbidden: ' + name)
    return original_import(name, *args, **kwargs)
builtins.__import__ = headless_import

from core.result_export import iter_transformed_rows, write_csv, write_excel
from openpyxl import load_workbook

with tempfile.TemporaryDirectory() as directory:
    path = Path(directory)
    rows = lambda: iter_transformed_rows(['name', 'data'], [['中文', b'\\x00\\xff']], False, True, False)
    write_csv(path / 'result.csv', rows())
    write_excel(path / 'result.xlsx', rows(), header_rows=1)
    with (path / 'result.csv').open(encoding='utf-8-sig', newline='') as handle:
        assert list(csv.reader(handle)) == [['name', 'data'], ['中文', '0x00ff']]
    workbook = load_workbook(path / 'result.xlsx', read_only=True)
    try:
        assert list(workbook.active.values) == [('name', 'data'), ('中文', '0x00ff')]
    finally:
        workbook.close()
"""
        result = subprocess.run(
            [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_replacement_failure_preserves_target_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            for suffix, writer in (("csv", write_csv), ("xlsx", write_excel)):
                with self.subTest(suffix=suffix):
                    path = Path(directory) / f"original.{suffix}"
                    path.write_bytes(b"original")
                    with patch("core.result_export.os.replace", side_effect=PermissionError("locked")):
                        with self.assertRaisesRegex(PermissionError, "locked"):
                            writer(path, [["new"]])
                    self.assertEqual(path.read_bytes(), b"original")
                    self.assertEqual(list(Path(directory).glob(f".original.*.{suffix}")), [])


if __name__ == "__main__":
    unittest.main()
