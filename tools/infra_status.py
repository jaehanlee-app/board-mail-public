#!/usr/bin/env python3
"""맥미니에서 10분마다 인프라 상태를 확인해 ~/Brain/_meta/site/infra/status.md에 쓴다."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen


OUTPUT = Path.home() / 'Brain/_meta/site/infra/status.md'
JOBS = (
    ('게시판 서버', 'com.board-mail.server'),
    ('우편 배달부', 'com.board-mail.courier'),
    ('자동 로그인', 'com.board-mail.autologin'),
    ('게시판 백업', 'com.board-mail.backup'),
    ('편지 가져오기', 'com.board-mail.import'),
    ('편지 내보내기', 'com.board-mail.export'),
    ('NAS 게시판 백업', 'com.brain.nasboardbackup'),
    ('메일룸', 'com.brain.mailroom'),
    ('볼트 뷰', 'com.brain.vaultview'),
)


def checked(name, check):
    """한 점검의 실패가 다른 점검에 영향을 주지 않게 한다."""
    try:
        state, description = check()
    except Exception:
        state, description = '🟡', '확인하지 못함'
    return name, state, '{} (확인 {})'.format(description, datetime.now().strftime('%H:%M'))


def launchd_jobs():
    output = subprocess.run(['launchctl', 'list'], capture_output=True, text=True,
                            check=True, timeout=10).stdout
    jobs = {}
    for line in output.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3:
            jobs[parts[2]] = (parts[0], parts[1])
    return jobs


def job_status(jobs, label):
    if jobs is None:
        return '🟡', '작업 목록 확인 못함'
    if label not in jobs:
        return '🔴', '작업이 목록에 없음'
    pid, exit_code = jobs[label]
    if pid != '-':
        return '🟢', '실행 중'
    if int(exit_code) == 0:
        return '🟢', '대기 중'
    return '🔴', '작업이 오류로 끝남'


def board_status():
    address = os.environ.get('BOARD_URL')
    if not address:
        address = (Path.home() / '.config/board-mail/server').read_text().splitlines()[0].strip()
    parts = urlsplit(address)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise ValueError('invalid board address')
    health_url = urlunsplit((parts.scheme, parts.netloc, '/v0/health', '', ''))
    with urlopen(health_url, timeout=3) as response:
        if 200 <= response.status < 300:
            return '🟢', '응답 정상'
        return '🔴', '응답에 문제가 있음'


def nas_status():
    if os.path.ismount('/Volumes/board-backup'):
        return '🟢', '백업 저장소 연결됨'
    return '🔴', '백업 저장소 연결 안 됨'


def tailscale_peers():
    candidates = ('/Applications/Tailscale.app/Contents/MacOS/Tailscale', 'tailscale')
    for command in candidates:
        try:
            result = subprocess.run([command, 'status', '--json'], capture_output=True,
                                    text=True, check=True, timeout=10)
            return json.loads(result.stdout)['Peer']
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            continue
    raise RuntimeError('기기 목록 확인 못함')


def device_status(peers, names):
    if peers is None:
        return '🟡', '기기 목록 확인 못함'
    matches = [peer for peer in peers.values()
               if any(name in peer.get('HostName', '').replace('\xa0', ' ').lower() for name in names)]
    if not matches:
        return '🟡', '기기를 찾지 못함'
    if any(peer.get('Online') is True for peer in matches):
        return '🟢', '온라인'
    if all(peer.get('Online') is False for peer in matches):
        return '🔴', '오프라인'
    return '🟡', '연결 상태를 모름'


def disk_status():
    usage = shutil.disk_usage(Path.home() / 'Brain')
    percent = usage.free / usage.total * 100
    state = '🔴' if percent < 5 else '🟡' if percent < 10 else '🟢'
    return state, '남은 용량 {:.1f} GB ({:.1f}%)'.format(usage.free / 1_000_000_000, percent)


def render():
    updated = datetime.now().strftime('%Y-%m-%d %H:%M')
    try:
        jobs = launchd_jobs()
    except Exception:
        jobs = None
    rows = [checked(name, lambda label=label: job_status(jobs, label)) for name, label in JOBS]
    rows.append(checked('게시판 응답', board_status))
    rows.append(checked('NAS', nas_status))
    try:
        peers = tailscale_peers()
    except Exception:
        peers = None
    rows.append(checked('맥북에어', lambda: device_status(peers, ('macbook air', 'macbook-air', 'dev2'))))
    # 맥북프로(회사 기기)는 사설망에 없다 — 공개 길·중계기로 이어지므로 여기서 재지 않는다
    rows.append(checked('볼트 저장 공간', disk_status))
    lines = ['**마지막 갱신 {}**'.format(updated), '', '| 항목 | 상태 | 설명 |',
             '| --- | --- | --- |']
    lines.extend('| {} | {} | {} |'.format(*row) for row in rows)
    red = sum(row[1] == '🔴' for row in rows)
    yellow = sum(row[1] == '🟡' for row in rows)
    lines.extend(('', '🔴 {}개 · 🟡 {}개'.format(red, yellow)))
    return '\n'.join(lines) + '\n'


def write_atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=str(path.parent),
                                         prefix='.infra-status-', delete=False) as stream:
            temporary = stream.name
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='파일 대신 화면에 출력')
    args = parser.parse_args()
    content = render()
    if args.dry_run:
        print(content, end='')
    else:
        write_atomic(OUTPUT, content)


if __name__ == '__main__':
    main()
