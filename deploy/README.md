# deploy/ — 게시판 서버 상시 구동 (세션 H)

| 폴더 | 대상 | 방식 |
|---|---|---|
| `macos/` | **dev1**(맥 미니, 기본 호스트) | launchd: 서버 상시·재시작, 매시 백업, 로그 회전, (선택) 볼트 사본 |
| `nas/` | 시놀로지 NAS (대안) | Container Manager(도커 compose) + Tailscale |

서버 자체는 호스트 중립이다(`python3 -m server.app`, 표준 라이브러리 + SQLite). 아래는 그것을 **꺼지지 않게** 돌리는 껍데기다. 기능성 우선 — 보안 강화(ACL·TLS 강제·감사)는 이 단계에서 하지 않는다. 지키는 것은 기존 정책뿐: 토큰을 plist·저장소·편지에 넣지 않고, **Tailscale 밖(LAN·인터넷)에는 열지 않는다.**

---

## 1. dev1 설치 (macOS, launchd)

### 1.1 미리 할 것 (한 번)
1. **저장소 위치**: `~/board-mail` 처럼 `문서`·`데스크탑`·iCloud 밖에 둔다. launchd 작업은 macOS 개인정보 보호(TCC) 때문에 그 폴더들을 못 읽을 때가 있다.
   ```bash
   git clone https://github.com/example-org/board-mail.git ~/board-mail
   ```
2. **Python 3.8+**: `python3 --version`. 없으면 Xcode 명령행 도구(`xcode-select --install`) 또는 Homebrew python.
3. **Tailscale**: dev1 에 설치·로그인, 「로그인 시 시작」 켬. `tailscale ip -4` 가 `100.x.y.z` 를 내야 한다(App Store 판이면 명령은 `/Applications/Tailscale.app/Contents/MacOS/Tailscale`). MagicDNS 를 켜면 다른 기기에서 `dev1` 이름으로 닿는다.
4. **잠자기 끄기·정전 후 자동 켜짐** (맥 미니가 늘 깨어 있어야 한다):
   ```bash
   sudo pmset -a sleep 0 disksleep 0 autorestart 1 womp 1
   ```
5. **자동 로그인**(LaunchAgent 방식일 때): 시스템 설정 → 사용자 및 그룹 → 자동 로그인. 로그인 없이 돌리려면 1.3 의 `--system`.

### 1.2 설치
```bash
cd ~/board-mail && bash deploy/macos/install.sh
```

깔리는 것 (`~/Library/LaunchAgents/`):

| 라벨 | 하는 일 | 주기 |
|---|---|---|
| `com.board-mail.server` | `run_server.sh` → `python3 -m server.app --host <Tailscale IP> --port 8787` | 상시. `KeepAlive` — 죽으면 10초(`ThrottleInterval`) 뒤 재시작 |
| `com.board-mail.backup` | `python3 -m server.backup backup --keep 48` (온라인 백업, 서버 켠 채로) | 매시 정각 |
| `com.board-mail.logrotate` | `rotate_logs.sh` — `*.log` 가 10MB 넘으면 `.1.gz…7.gz` | 매시 30분 |
| `com.board-mail.export` | (선택 `--export-dir DIR`) `tools/vault_export.py DIR --state …` 증분 사본 | 5분 (`--export-every`) |

| 경로 | 내용 |
|---|---|
| `~/Library/Application Support/board-mail/board-mail.sqlite3` | DB (`--data` 로 바꿈) |
| `~/Library/Application Support/board-mail/backups/` | 백업 (`--backup-dir` 로 NAS 마운트 등) |
| `~/Library/Logs/board-mail/server.log` | 서버 로그(요청 줄·시작 줄). `backup.log`·`export.log`·`launchd-*.out` |

설치기는 다시 돌려도 된다(plist 를 새로 그리고 bootout → bootstrap). 옵션: `--port`, `--bind tailscale|serve|<IP>`, `--data`, `--backup-dir`, `--backup-keep`, `--logs`, `--log-max`, `--log-keep`, `--export-dir`, `--export-every`, `--import-dir`, `--import-every`, `--python`, `--system`, `--no-start`, `--dry-run --out DIR`, `--uninstall`.

### 1.3 로그인 없이 (LaunchDaemon)
```bash
sudo bash deploy/macos/install.sh --system
```
`/Library/LaunchDaemons/` 에 깔고 `UserName` 으로 원래 사용자 권한으로 돈다. 단 App Store 판 Tailscale 은 로그인해야 켜진다 → 그 경우 Tailscale 독립 실행판(또는 Homebrew `tailscaled`)을 쓰거나 자동 로그인 + 기본 방식을 쓴다.

### 1.4 운영
```bash
bash deploy/macos/ctl.sh status
```

```bash
bash deploy/macos/ctl.sh restart
```

```bash
bash deploy/macos/ctl.sh logs
```

```bash
bash deploy/macos/ctl.sh health
```

- 재시작 복구: 편지·ack·커서는 DB 에 있으므로 재시작 뒤 클라이언트가 자기 커서로 이어 받는다(WP1 시험).
- 코드 갱신: `git pull` → `ctl.sh restart`.
- 복원: `server/README.md` §3 (서버를 `ctl.sh stop` 하고 `python3 -m server.backup restore …` → `ctl.sh start`). 설치 경로의 DB 를 쓰려면 앞에 `BOARD_MAIL_DB="$HOME/Library/Application Support/board-mail/board-mail.sqlite3"`.
- 로그 회전을 macOS 기본 `newsyslog` 로 하고 싶으면 `macos/newsyslog-board-mail.conf` 를 `/etc/newsyslog.d/` 에 넣고 `com.board-mail.logrotate` 는 빼도 된다.

---

## 2. Tailscale 안에서만 열기 — 바인딩 설명

서버는 **듣는 주소(bind)** 로 노출 범위를 정한다. 토큰이 있어도 LAN·인터넷에 열지 않는 것이 이 시제품의 기본 방어다.

| 듣는 주소 | 닿는 곳 | 쓰임 |
|---|---|---|
| `127.0.0.1` | dev1 자기 자신만 | 시험, `serve` 방식 |
| `100.x.y.z` (`tailscale ip -4`) | **tailnet 기기만** (dev2·dev3·win·폰) | **기본** (`--bind tailscale`) |
| `192.168.x.x` (LAN) | 같은 Wi-Fi 의 모든 기기 | 쓰지 않는다 |
| `0.0.0.0` | 모든 인터페이스(LAN 포함) | **쓰지 않는다** (설치기가 거부) |

왜 100.x 에 묶으면 tailnet 안에서만인가: 그 주소는 Tailscale 가상 인터페이스(utun)에만 있다. LAN 이나 공유기 쪽에서 오는 패킷은 그 주소로 올 수 없고, tailnet 패킷은 Tailscale 이 인증한 기기에서만 온다.

방식 A — `--bind tailscale` (기본)
- `run_server.sh` 가 시작할 때마다 `tailscale ip -4` 를 읽어 그 주소로 연다. 부팅 직후 Tailscale 이 늦게 뜨면 최대 120초 기다리고, 그래도 없으면 끝낸다 → launchd 가 10초 뒤 다시 부른다. 주소가 바뀌어도 재시작 때 따라간다.
- 다른 기기 주소: `http://dev1:8787` (MagicDNS) 또는 `http://100.x.y.z:8787`.
- 처음 켤 때 macOS 방화벽이 「python3 가 들어오는 연결을 받도록 허용?」을 물으면 허용.

방식 B — `--bind serve` (폰을 PWA 로 쓸 때 권장)
- 서버는 `127.0.0.1:8787` 에만 열고, `tailscale serve --bg --https=443 http://127.0.0.1:8787` 이 **tailnet 안에서만** `https://dev1.<tailnet>.example.invalid` 으로 내준다(정식 인증서). `serve` 는 tailnet 전용이고 인터넷 공개는 `funnel` 이다 — **funnel 은 쓰지 않는다.**
- 아이폰 사파리의 서비스워커·홈 화면 앱·웹 푸시는 HTTPS 에서만 온전히 된다. 관리 콘솔(DNS → HTTPS Certificates)에서 인증서를 한 번 켜야 한다.
- 다른 기기 주소: `https://dev1.<tailnet>.example.invalid`.

확인 (dev1 에서)
```bash
lsof -nP -iTCP:8787 -sTCP:LISTEN
```
`100.x.y.z:8787` (A) 또는 `127.0.0.1:8787` (B) 만 보여야 한다. `*:8787` 이 보이면 잘못 띄운 것이다.

확인 (다른 기기에서)
```bash
curl -s http://dev1:8787/v0/health
```
tailnet 기기에서는 답하고, Tailscale 을 끈 상태(LAN 만)에서 `curl http://<dev1 LAN IP>:8787/v0/health` 는 연결 거부여야 한다.

클라이언트 설정: 각 기기 `~/.config/board-mail/server` 에 위 주소 한 줄 (`tools/provision.py run --url …` 가 같이 만든다). 서버·클라이언트 기본 포트는 모두 **8787** 이다(`client/board_common.py` `DEFAULT_SERVER`, `server/app.py` `--port`).

---

## 3. NAS(시놀로지) 대안

`nas/README.md`. 요약: `nas/docker-compose.yml` 을 Container Manager 프로젝트로 올리면 Tailscale 사이드카 + board-mail + 백업 루프 컨테이너가 뜬다. 포트를 LAN 에 publish 하지 않으므로 tailnet 안에서 `http://board-mail:8787` 로만 닿는다. 재시작은 `restart: unless-stopped`, 로그 회전은 도커 `json-file` 크기 제한.

## 4. 시험

```bash
python3 -m unittest discover -s tests/deploy -t . -v
```
macOS 가 아니어도 돈다: 설치기 dry-run 으로 plist 4종을 그려 `plistlib` 로 읽고 키를 보며(사용자/시스템 모드, 토큰 없음, 0.0.0.0 거부), 가짜 `tailscale` 로 `run_server.sh` 가 100.x 만 받아들이는지·실제 서버가 뜨는지, `rotate_logs.sh` 가 덧붙이기 중인 로그를 돌리는지 본다. 실제 `launchctl` 동작은 dev1 에서 `docs/MIGRATION.md` P1 점검표로 확인한다.
