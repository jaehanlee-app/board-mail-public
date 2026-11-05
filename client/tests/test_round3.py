# -*- coding: utf-8 -*-
"""자체 검토 라운드 3 + 다른 세션 지적(E2E KD-1·프록시, 통합 F 검토) 회귀 시험."""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import board_inbox  # noqa: E402
import board_send  # noqa: E402
import board_watch  # noqa: E402
from fake_server import FakeServer, Store  # noqa: E402
from test_client import ME, OTHER, TOK, Base, call, free_port, read  # noqa: E402
from test_edges import Bg, setup_env  # noqa: E402


class Round3Test(Base):
    def vault(self):
        root = os.path.join(self.tmp, "Mobile Documents", "vault")
        box = os.path.join(root, "_meta", "handoffs")
        os.makedirs(box)
        os.makedirs(os.path.join(root, "_meta", "tools"))
        ipy = os.path.join(root, "_meta", "tools", "inbox.py")
        with open(ipy, "w", encoding="utf-8") as fh:
            fh.write("import os\nbox=%r\nfor n in sorted(os.listdir(box)):\n    print('    0일  low    [to              ] ' + n)\n" % box)
        return box, ipy

    def test_kd1_vault_fallback_marks_frontmatter_id(self):
        """KD-1(E2E D): 볼트 폴백으로 깬 손편지가 서버 복구 뒤 같은 id 로 올라오면 다시 깨던 것 → frontmatter id 도 알린 셈."""
        box, ipy = self.vault()
        port = free_port()
        os.environ["BOARD_TOKEN"] = "tok-meta"
        url = f"http://127.0.0.1:{port}"
        w = Bg([ME, "--server", url, "--inbox-py", ipy, "--fail-limit", "1", "--interval", "0.1",
                "--fallback-interval", "0.2", "--timeout", "0.5"])
        time.sleep(0.8)
        with open(os.path.join(box, "261105_infra-to-meta_손편지.md"), "w", encoding="utf-8") as fh:
            fh.write("---\nfrom: role:lead\nto: role:coordinator\nstatus: open\nid: 261105-1_role__lead_777\n---\n\n# x\n")
        code, out, _ = w.result(self)
        self.assertIn("볼트 폴백", out)
        with FakeServer(TOK, port=port) as srv:
            srv.store.add(id="261105-1_role__lead_777", **{"from": OTHER}, to=[ME], subject="같은 편지")
            code, out, _ = call(board_watch.main, [ME, "--server", url, "--once"])
        self.assertIn("새 편지 없음", out)

    def test_cursor_ahead_409_resets(self):
        """통합 F 서버: since 가 서버보다 앞이면 409 cursor_ahead — 감시가 400·409 를 무한 반복하던 것 → 커서 버림."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.cursor_check = True
            srv.store.health_cursor = False                  # 시작 때 /health 대조가 아니라 409 경로를 본다
            bc.save_json(bc.state_path(ME), {"cursor": "999", "seen": []})
            w = Bg([ME, "--interval", "0.1"])
            time.sleep(0.5)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "409 뒤"})
            code, out, err = w.result(self)
        self.assertIn("409 뒤", out)
        self.assertIn("커서가 서버보다 앞", err)

    def test_server_down_bell_key_marked(self):
        """통합 F: 서버 불통 초인종(볼트 이름)으로 깬 뒤 같은 id 가 게시판으로 오면 다시 깨던 것 → 열쇠(id)도 알린 셈."""
        os.makedirs(bc.bell_dir(ME))
        bc.ring(ME, "261105_hand.md", key="261105-9_role__lead_9")
        os.environ["BOARD_TOKEN"] = "tok-meta"
        call(board_watch.main, [ME, "--server", "http://127.0.0.1:9", "--timeout", "0.3", "--interval", "0.1"])
        with FakeServer(TOK) as srv:
            setup_env(srv)
            srv.store.add(id="261105-9_role__lead_9", **{"from": OTHER}, to=[ME], subject="같은")
            self.assertIn("새 편지 없음", call(board_watch.main, [ME, "--once"])[1])

    def test_stale_bell_folder_not_rung(self):
        """통합 F: 24시간 안 돈 감시의 bell 폴더는 누르지 않는다(.alive)."""
        os.makedirs(bc.bell_dir(ME))
        old = time.time() - 3 * 86400
        os.utime(bc.bell_dir(ME), (old, old))
        self.assertFalse(bc.ring(ME, "x.md"))
        self.assertNotIn(ME, bc.bell_boards())
        bc.touch_alive(ME)
        self.assertTrue(bc.ring(ME, "x.md"))

    def test_watch_touches_alive(self):
        with FakeServer(TOK) as srv:
            setup_env(srv)
            call(board_watch.main, [ME, "--once"])
        self.assertTrue(os.path.exists(os.path.join(bc.bell_dir(ME), ".alive")))

    def test_proxy_env_is_bypassed(self):
        """E2E D: 기기에 HTTP_PROXY 가 있으면 urlopen 이 내부망 요청을 프록시로 보냈다 → 기본은 직접 연결."""
        dead = f"http://127.0.0.1:{free_port()}"
        keys = ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy", "BOARD_USE_PROXY")
        old = {k: os.environ.get(k) for k in keys}
        try:
            for k in keys:
                os.environ.pop(k, None)
            os.environ["HTTP_PROXY"] = os.environ["http_proxy"] = dead
            with FakeServer(TOK) as srv:
                self.assertTrue(bc.Client(srv.url, "tok-meta", timeout=2).health()["ok"])
                os.environ["BOARD_USE_PROXY"] = "1"
                with self.assertRaises(bc.Unreachable):
                    bc.Client(srv.url, "tok-meta", timeout=2).health()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_status_from_server_field_wins_over_meta(self):
        """라운드 3: 상태 API 로 done 이 된 볼트 편지(meta.status=open 그대로)를 열린 것으로 세던 것 → 서버 status 우선."""
        with FakeServer(TOK) as srv:
            setup_env(srv)
            l, _ = srv.store.add(**{"from": OTHER, "to": [ME], "subject": "v", "meta": {"status": "open"}})
            l["status"] = "done"
            self.assertIn("열린 핸드오프 0통", call(board_inbox.main, [ME])[1])

    def test_send_413_message(self):
        """라운드 3: body_md 가 1MB 넘으면 서버 413 — 「서버 거절」 대신 무엇이 문제인지 알려 준다."""
        p = self.write("big.md", "---\nfrom: role:coordinator\nto: role:x\n---\n\n# 큰 편지\n" + "가" * 400000)
        with FakeServer(TOK) as srv:
            setup_env(srv)
            code, _, err = call(board_send.main, [p, "--no-ring"])
        self.assertEqual(code, 2)
        self.assertIn("1MB", err)

    def test_multi_rearm_hint_contains_all_addresses(self):
        with FakeServer(dict(TOK, **{"tok-x": "proj:x"})) as srv:
            os.environ["BOARD_URL"] = srv.url
            for tok, addr in (("tok-meta", ME), ("tok-x", "proj:x")):
                p = os.path.join(bc.config_dir(), "tokens", bc.url_addr(addr))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as fh:
                    fh.write(tok)
            os.environ.pop("BOARD_TOKEN", None)
            srv.store.add(**{"from": OTHER, "to": [ME], "subject": "a"})
            _, out, _ = call(board_watch.main, [ME, "proj:x", "--wait", "5"])
        self.assertIn(f"board_watch.py {ME} proj:x --wait 5", out)


if __name__ == "__main__":
    unittest.main()
