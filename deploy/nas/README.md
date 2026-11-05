# NAS(시놀로지) 도커 대안

SPEC 「사용자 결정 사항」의 호스트가 NAS 로 정해지면 쓴다. 기본은 dev1(`deploy/macos/`). 서버 코드·DB 형식은 같으므로 **dev1 백업 파일을 그대로 NAS `data/` 에 넣으면 옮겨진다**(반대도 같다).

전제: DSM 7.2+, 패키지 센터의 **Container Manager**, NAS 에 SSH 또는 File Station. x86_64·ARM64 모두(`python:3.12-slim` 은 둘 다 있다).

## 방식 A — Tailscale 사이드카 (권장)

```
[tailscale 컨테이너] ← tailnet 100.x (이름: board-mail)
   └ board-mail 컨테이너 (network_mode: service:tailscale, 0.0.0.0:8787 — 포트를 LAN 에 publish 하지 않음)
[backup 컨테이너] 같은 data/ 볼륨, 네트워크 없음, 매시 백업
```

LAN 기기에서는 닿지 않는다(포트 publish 없음). 사이드카 네트워크 공간에는 tailnet 말고 도커 브리지도 있어서 NAS 자신과 같은 도커 네트워크의 컨테이너에서는 닿는다 — 내부용이라 허용.

1. Tailscale 관리 콘솔 → Settings → Keys → **Auth key** 발급(재사용 가능, 만료 넉넉히. 태그를 쓰면 만료 없음).
2. NAS 에 저장소를 둔다(예: `/volume1/docker/board-mail`):
   ```bash
   git clone https://github.com/example-org/board-mail.git /volume1/docker/board-mail
   ```
3. `.env` 만들기 — `deploy/nas/env.example` 을 `deploy/nas/.env` 로 복사하고 `TS_AUTHKEY` 를 채운다(git 에 안 올라간다).
4. Container Manager → 프로젝트 → 만들기 → 경로 `/volume1/docker/board-mail/deploy/nas`, 소스 「기존 docker-compose.yml 사용」 → 빌드·시작.
   SSH 라면:
   ```bash
   cd /volume1/docker/board-mail/deploy/nas && sudo docker compose up -d --build
   ```
5. 관리자 토큰 발급:
   ```bash
   sudo docker compose exec board-mail python3 -m server.admin issue --admin --label phone
   ```
6. 확인 (tailnet 기기에서):
   ```bash
   curl -s http://board-mail:8787/v0/health
   ```

- `/dev/net/tun` 이 없다는 오류면 NAS 에서 한 번 `sudo insmod /lib/modules/tun.ko` (부팅마다: 제어판 → 작업 스케줄러 → 부팅 시 루트로). 그래도 안 되면 compose 의 `TS_USERSPACE: "true"` 로 바꾸고 `devices`·`cap_add` 를 빼고, 아래 「userspace 일 때」를 따른다.
- userspace 일 때: 사이드카 안에 tailnet 인터페이스가 없으므로 board-mail 은 `127.0.0.1` 로 듣게 하고(`BOARD_MAIL_HOST: 127.0.0.1`), `sudo docker compose exec tailscale tailscale serve --bg --http=8787 http://127.0.0.1:8787` 로 tailnet 에 낸다.
- 재시작: `restart: unless-stopped` (NAS 재부팅 뒤에도 뜬다). 로그 회전: `json-file` 10MB×7. 로그 보기: Container Manager → 컨테이너 → 로그, 또는 `sudo docker compose logs -f board-mail`.
- 백업 위치: `deploy/nas/data/backups/` (48개). Hyper Backup 으로 이 폴더를 다른 곳에 한 번 더 뜬다.
- 갱신: `git pull` → `sudo docker compose up -d --build`.
- 레지스트리 제한(429)으로 기본 이미지를 못 받으면 compose `build.args` 에 `BASE: <미러>/python:3.12-slim` 을 준다(Dockerfile `ARG BASE`).

## 방식 B — DSM 의 Tailscale 패키지 + 호스트 네트워크

패키지 센터 Tailscale 을 이미 쓰고 있으면 사이드카 없이:

```yaml
services:
  board-mail:
    build: {context: ../.., dockerfile: deploy/nas/Dockerfile}
    network_mode: host
    environment: {BOARD_MAIL_HOST: 127.0.0.1, BOARD_MAIL_PORT: "8787"}
    volumes: ["./data:/data"]
    restart: unless-stopped
```
그리고 NAS SSH 에서 `sudo tailscale serve --bg --http=8787 http://127.0.0.1:8787` (HTTPS 를 원하면 `--https=443`). DSM 의 Tailscale 패키지는 보통 userspace 로 돌아 `tailscale0` 인터페이스가 없으므로 100.x 에 직접 bind 하지 말고 이렇게 `serve` 로 낸다. LAN IP 나 `0.0.0.0` 으로 열지 않는다(DSM 방화벽을 믿지 않는다).

## dev1 ↔ NAS 옮기기

1. 옛 호스트: 클라이언트들이 볼트 폴백으로 넘어가도 되는 시간에 서버를 멈춘다(`ctl.sh stop` / `docker compose stop board-mail`).
2. 옛 호스트에서 마지막 백업: `python3 -m server.backup backup` (또는 그냥 DB 파일 복사 — 서버가 멈췄으면 안전).
3. 새 호스트 `data/board-mail.sqlite3` (NAS) 또는 `~/Library/Application Support/board-mail/board-mail.sqlite3` (dev1) 로 복사 → 켠다.
4. 기기들의 `~/.config/board-mail/server` 를 새 주소로 바꾼다(토큰은 DB 에 해시로 있으니 그대로 쓴다).
5. `docs/MIGRATION.md` 「장애·폴백 복구 대조」로 그사이 볼트 편지를 메운다.
