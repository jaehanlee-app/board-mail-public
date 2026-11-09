"""iCloud 가 내려받지 않은(dataless) 파일을 스스로 내려받게 요청한다 (brctl download).

읽기가 일시 오류(EDEADLK·시간 초과)로 건너뛰어질 때 부른다 — 사람이 대신 brctl 을 돌려 주지 않아도
다음 틱엔 내려받아져 있게 한다. 기다리지 않는다(요청만, 최대 timeout 초). 실패해도 조용히 넘어간다.
한 번 실행에서 MAX_PER_RUN 건까지만, 같은 파일은 한 번만 부른다. BOARD_MAIL_NO_BRCTL=1 이면 끈다.
"""
import os
import shutil
import subprocess

MAX_PER_RUN = 50
_asked = set()


def request_download(path, timeout=10.0):
    """→ True: 요청을 보냈다 / False: 안 보냈다(꺼짐·brctl 없음·이미 요청·한도)."""
    p = str(path)
    if os.environ.get("BOARD_MAIL_NO_BRCTL") or p in _asked or len(_asked) >= MAX_PER_RUN:
        return False
    exe = shutil.which("brctl") or ("/usr/bin/brctl" if os.path.exists("/usr/bin/brctl") else "")
    if not exe:
        return False
    _asked.add(p)
    try:
        subprocess.run([exe, "download", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
    except Exception:  # noqa: BLE001
        return False
    return True
