import os
import pathlib
import sys

# `cd server && python -m unittest` 로 돌려도 `server` 패키지를 찾게 한다
_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# 시험은 등록 안 된 주소로도 편지를 보낸다 — 받는 주소 검사(unknown_recipient)는 끄고 시작, 그 시험만 켠다
os.environ.setdefault("BOARD_MAIL_STRICT_RECIPIENTS", "0")
