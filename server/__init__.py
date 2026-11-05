"""board-mail WP1 서버 — Python 3 표준 라이브러리 + SQLite.

모듈:
  store     스키마·토큰·편지 저장 (SQLite)
  masking   비밀 마스킹 (masked_count)
  letterfmt 볼트 마크다운(frontmatter) 재구성
  app       HTTP API v0 (`python3 -m server.app`)
  admin     토큰 발급 CLI (`python3 -m server.admin`)
  backup    백업·복원 (`python3 -m server.backup`)
"""

API_VERSION = "v0"
SERVER_VERSION = "0.1.0"
