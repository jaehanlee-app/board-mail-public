import pathlib
import sys

# `cd server && python -m unittest` 로 돌려도 `server` 패키지를 찾게 한다
_ROOT = str(pathlib.Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
