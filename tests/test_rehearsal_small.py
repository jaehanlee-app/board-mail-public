"""리허설 축소판(편지 120통·트래픽 0.2) — 매번 도는 시험. 전체는 `python3 tests/rehearsal.py`."""
import contextlib
import io
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from tests import rehearsal  # noqa: E402


class RehearsalSmall(unittest.TestCase):
    def test_small(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = rehearsal.main(["--letters", "120", "--traffic", "0.2", "--quiet"])
        self.assertEqual(rc, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
