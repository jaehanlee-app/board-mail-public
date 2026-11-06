# board-mail — 한 줄 명령.  make dev · make test · make test-fast · make e2e · make resync
PY ?= python3

.PHONY: dev test test-fast test-server test-client test-contract test-roundtrip test-deploy test-provision test-hook test-rehearsal test-web e2e resync clean

dev:            ## 개발 서버 + 시험 토큰 + 클라이언트 설정(.dev/)  — HOST=0.0.0.0 make dev 면 폰에서 접속
	$(PY) tools/dev.py

test: test-server test-client test-contract test-roundtrip test-deploy test-provision test-hook test-rehearsal test-web   ## 전체 시험
	@echo "✅ 전체 시험 통과"

test-fast: test-server test-contract   ## 빠른 확인

test-server:
	$(PY) -m unittest discover -s server/tests -t .
test-client:
	$(PY) -m unittest discover -s client/tests -t .
test-contract:  ## 실제 서버 × 클라이언트 × 폰 웹(node+playwright 있으면)
	$(PY) -m unittest discover -s tests/contract -t .
test-roundtrip: ## 볼트 편지 바이트 왕복
	$(PY) -m unittest discover -s tests/roundtrip -t .
test-deploy:
	$(PY) -m unittest discover -s tests/deploy -t .
test-provision: ## 80명 토큰 배정(provision.py)
	$(PY) -m unittest discover -s tests/provision -t .
test-hook:      ## 세션 훅(감시 자동 장전)
	$(PY) -m unittest discover -s tests/session_hook -t .
test-rehearsal: ## P1→P3 이전 리허설 축소판(120통)
	$(PY) -m unittest tests.test_rehearsal_small
test-web:
	$(PY) -m unittest web.tests.test_ntfy_bridge
	@if command -v node >/dev/null; then node web/tests/md_test.js; else echo "(node 없음 — md_test 건너뜀)"; fi

e2e:            ## 공통 측정 S1~S7 (짧게)
	$(PY) tests/e2e/selftest_faults.py
	$(PY) tests/e2e/run_e2e.py --wp1 . --quick

resync:         ## 작업 브랜치들을 integration 에 다시 합치고 시험
	tools/resync.sh

clean:
	rm -rf .dev tests/e2e/results
	find . -name __pycache__ -prune -exec rm -rf {} +
