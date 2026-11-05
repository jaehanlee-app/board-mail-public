#!/usr/bin/env python3
"""옛 이름 — `tools/provision.py` 로 합쳤다. 그대로 넘긴다.

    assign_boards.py roster --from-vault DIR   →  provision.py roster --from-vault DIR
    assign_boards.py plan  roster.csv          →  provision.py check  roster.csv
    assign_boards.py issue roster.csv --out D  →  provision.py run    roster.csv --out D
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import provision  # noqa: E402

MAP = {"plan": "check", "issue": "run"}

if __name__ == "__main__":
    argv = list(sys.argv[1:])
    for i, x in enumerate(argv):
        if x in MAP or x == "roster":
            argv[i] = MAP.get(x, x)
            break
    argv = [x for x in argv if x != "--reissue"] + (["--rotate"] if "--reissue" in argv else [])
    sys.exit(provision.main(argv))
