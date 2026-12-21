# -*- coding: utf-8 -*-
"""watch_guard(끊김 탐지기) 시험 — 서버 /v0/admin/waiting 계약은 fake_server 가 흉내 낸다."""
import datetime
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import board_common as bc  # noqa: E402
import watch_guard  # noqa: E402
from fake_server import FakeServer  # noqa: E402
from test_client import TOK, Base, call  # noqa: E402

T0 = datetime.datetime(2026, 11, 11, 12, 0, 0, tzinfo=bc.KST)
CSV = """address,team,device,label
role:a1,infra,dev2,
role:a2,infra,dev2,
role:a3,infra,dev2,
role:m1,infra,dev1,
role:m2,infra,dev1,
role:solo,infra,win,
role:ph,user,phone,
"""


def at(minutes):
    return T0 + datetime.timedelta(minutes=minutes)


class GuardBase(Base):
    def setUp(self):
        super().setUp()
        self.roster = self.write("roster.csv", CSV)
        os.environ["BOARD_MAIL_ADMIN_TOKEN"] = "admin-token"

    def tearDown(self):
        os.environ.pop("BOARD_MAIL_ADMIN_TOKEN", None)
        super().tearDown()

    def srv(self):
        s = FakeServer(TOK)
        s.__enter__()
        self.addCleanup(s.__exit__, None, None, None)
        s.store.waiting = {}
        os.environ["BOARD_URL"] = s.url
        return s

    def sweep(self, srv, minutes, alive=(), gone=(), extra=()):
        """alive 주소는 대기 중, gone 은 그 시각 전에 마지막으로 보인 기록만(= 끊김)."""
        w = {}
        for ad in alive:
            w[ad] = {"waiting": 1, "last_wait_at": watch_guard.iso(at(minutes))}
        for ad, last in gone:
            w[ad] = {"waiting": 0, "last_wait_at": watch_guard.iso(at(last))}
        srv.store.waiting = w
        return call(watch_guard.main, ["--roster", self.roster, "--now", watch_guard.iso(at(minutes))] + list(extra))

    def sent(self, srv):
        return [l for l in srv.store.letters if l["from"] == "proj:client-tools"]

    def state(self):
        return bc.load_json(os.path.join(bc.config_dir(), "state", "watch_guard.json"), {})


class GuardTest(GuardBase):
    def test_never_seen_is_left_alone(self):
        srv = self.srv()
        code, out, _ = self.sweep(srv, 0)
        self.assertEqual(code, 0)
        code, out, _ = self.sweep(srv, 600)
        self.assertEqual(self.sent(srv), [])
        self.assertIn("본 적 없음 6", out)                      # phone 줄은 명단에서 빠진다

    def test_address_letter_after_one_hour_once_and_reset_on_recovery(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:solo", "role:a1", "role:a2"])
        self.sweep(srv, 30, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"])
        self.assertEqual(self.sent(srv), [])                   # 30분 — 아직
        self.sweep(srv, 61, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"])
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["role:solo"])
        self.assertEqual(got[0]["impact"], "high")
        self.assertIn("board_watch 재장전하라", got[0]["subject"])
        self.assertIn("board_watch.py role:solo", got[0]["body_md"])
        self.sweep(srv, 70, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"])
        self.assertEqual(len(self.sent(srv)), 1)               # 같은 끊김엔 재발송 없음
        self.sweep(srv, 80, alive=["role:solo", "role:a1", "role:a2"])   # 복구
        self.assertFalse(self.state()["addrs"]["role:solo"]["notified"])
        self.sweep(srv, 90, gone=[("role:solo", 80)], alive=["role:a1", "role:a2"])
        self.sweep(srv, 160, gone=[("role:solo", 80)], alive=["role:a1", "role:a2"])
        self.assertEqual(len(self.sent(srv)), 2)               # 새 끊김은 새 편지

    def test_courier_device_alive_by_registry_without_watch(self):
        """배달부 기기(dev1): 감시 없이도 등록부에 세션이 있으면 살아 있음 — 닫히면 1시간 뒤 배달부용 문구 편지."""
        import json
        srv = self.srv()
        reg = os.path.join(self.tmp, "sessions")
        os.makedirs(reg, exist_ok=True)
        with open(os.path.join(reg, f"{os.getpid()}.json"), "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "sessionId": "s", "name": "role:m1@dev1 · 시험",
                       "messagingSocketPath": "/tmp/x.sock", "status": "idle"}, fh)
        extra = ["--courier-device", "dev1", "--sessions", reg]
        code, out, _ = self.sweep(srv, 0, alive=["role:a1", "role:a2"], extra=extra)
        self.assertIn("대기 3 ", out)                        # a1 a2(감시) + m1(등록부)
        self.assertEqual(self.sent(srv), [])
        os.remove(os.path.join(reg, f"{os.getpid()}.json"))     # 세션 닫힘
        self.sweep(srv, 30, alive=["role:a1", "role:a2"], extra=extra)
        self.assertEqual(self.sent(srv), [])                   # 1시간 전
        self.sweep(srv, 92, alive=["role:a1", "role:a2"], extra=extra)   # 처음 안 보인 30분 + 1시간
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["role:m1"])
        self.assertIn("배달부 등록부", got[0]["subject"])
        self.assertNotIn("board_watch.py role:m1", got[0]["body_md"])   # 재장전하라고 안 한다
        # 옵션이 없으면 옛 동작 그대로(감시 기준)
        code, out, _ = code, out, _ = self.sweep(srv, 93, alive=["role:a1", "role:a2"])
        self.assertIn("끊김 1", out)

    def test_bridge_routes_are_alive_only_while_bridge_holds_lock(self):
        import fcntl
        import json
        srv = self.srv()
        cfg = self.write("bridge.json", json.dumps({"routes": [{"address": "role:solo"}, {"address": "role:ph"}]}))
        state = os.path.join(bc.config_dir(), "state")
        os.makedirs(state, exist_ok=True)
        lockpath = os.path.join(state, "codex-bridge.lock")
        self.assertEqual(watch_guard.bridge_alive_set(cfg), set())          # 브리지 안 돌면(잠금 없음) 비어 있다
        self.assertEqual(watch_guard.bridge_alive_set(cfg + ".nope"), set())  # 설정 없음
        extra = ["--bridge-config", cfg]
        self.sweep(srv, 0, alive=["role:solo", "role:a1", "role:a2"])         # solo 를 한 번 살아 있는 걸로 기록
        with open(lockpath, "a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)                                # 브리지가 도는 척
            self.assertEqual(watch_guard.bridge_alive_set(cfg), {"role:solo", "role:ph"})
            self.sweep(srv, 30, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=extra)
            self.sweep(srv, 100, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=extra)
            self.assertEqual(self.sent(srv), [])                               # 오경보 없음
        self.sweep(srv, 110, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=extra)
        self.sweep(srv, 180, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=extra)
        self.assertEqual(len(self.sent(srv)), 1)                               # 브리지가 죽으면 옛 판정대로 경보

    def test_gemini_and_cursor_bridges_use_their_own_locks_and_are_auto_included(self):
        import fcntl
        import json
        state = os.path.join(bc.config_dir(), "state")
        os.makedirs(state, exist_ok=True)
        for stem, addr in (("gemini-bridge", "role:gem"), ("cursor-bridge", "role:cur")):
            with open(os.path.join(bc.config_dir(), stem + ".json"), "w") as fh:
                json.dump({"routes": [{"address": addr}]}, fh)
        self.assertEqual(bc.bridge_lock_name("/x/gemini-bridge.json"), "gemini-bridge.lock")
        self.assertEqual(bc.bridge_lock_name("/x/other.json"), "codex-bridge.lock")
        self.assertEqual(bc.bridge_alive_union([]), set())                    # 아무 브리지도 안 돈다
        with open(os.path.join(state, "gemini-bridge.lock"), "a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)                                # 제미나이만 돈다
            self.assertEqual(bc.bridge_alive_union([]), {"role:gem"})         # 설정 폴더에서 자동으로 찾는다
            with open(os.path.join(state, "cursor-bridge.lock"), "a") as other:
                fcntl.flock(other, fcntl.LOCK_EX)
                self.assertEqual(bc.bridge_alive_union([]), {"role:gem", "role:cur"})

    def test_device_lead_table_routes_one_device_only(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:a1", "role:a2", "role:a3", "role:m1", "role:m2"])
        gone = [("role:a1", 0), ("role:a2", 0), ("role:a3", 0), ("role:m1", 0), ("role:m2", 0)]
        self.sweep(srv, 181, gone=gone, extra=["--device-lead", "dev2=role:r33@dev2"])
        got = {tuple(l["to"]) for l in self.sent(srv)}
        self.assertEqual(got, {("role:r33@dev2",), ("role:lead",)})   # dev2 만 바뀌고 dev1 는 팀장 그대로

    def test_device_lead_also_routes_address_and_escalation_letters(self):
        srv = self.srv()
        ex = ["--device-lead", "win=role:m1"]
        self.sweep(srv, 0, alive=["role:solo", "role:a1", "role:a2"])
        self.sweep(srv, 30, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=ex)
        self.sweep(srv, 61, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=ex)
        self.assertEqual([l["to"] for l in self.sent(srv)], [["role:m1"]])      # 주소별 편지 → 기기 담당
        self.sweep(srv, 30 + 1441, gone=[("role:solo", 0)], alive=["role:a1", "role:a2"], extra=ex)
        self.assertEqual([l["to"] for l in self.sent(srv)], [["role:m1"], ["role:m1"]])   # 승격도 meta 대신

    def test_whole_device_down_sends_one_summary_to_lead_not_per_address(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:a1", "role:a2", "role:a3", "role:m1", "role:m2"])
        gone = [("role:a1", 0), ("role:a2", 0), ("role:a3", 0)]
        live = ["role:m1", "role:m2"]
        self.sweep(srv, 90, gone=gone, alive=live)
        self.assertEqual(self.sent(srv), [])                   # 1시간은 넘었지만 기기째 끊김 — 주소별 편지 없음, 3시간 전
        self.sweep(srv, 181, gone=gone, alive=live)
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["role:lead"])
        self.assertIn("dev2", got[0]["subject"])
        for ad in ("role:a1", "role:a2", "role:a3"):
            self.assertIn(ad, got[0]["body_md"])
        self.sweep(srv, 400, gone=gone, alive=live)
        self.assertEqual(len(self.sent(srv)), 1)               # 같은 끊김엔 요약도 1회

    def test_most_of_device_down_with_some_alive_is_still_device_summary(self):
        """261112 dev2: 추적 14곳 중 9곳 끊김·5곳 생존 → 주소별 9통이 나갔던 결함."""
        srv = self.srv()
        ads = [f"role:b{i}" for i in range(10)]
        csv = "address,team,device,label\n" + "".join(f"{a},infra,big,\n" for a in ads)
        self.roster = self.write("roster2.csv", csv)
        self.sweep(srv, 0, alive=ads)
        gone = [(a, 0) for a in ads[:7]]
        live = ads[7:]
        self.sweep(srv, 90, gone=gone, alive=live)
        self.assertEqual(self.sent(srv), [])                   # 주소별 편지 없음
        self.sweep(srv, 181, gone=gone, alive=live)
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["role:lead"])
        self.assertIn("big", got[0]["subject"])

    def test_stale_down_on_awake_device_gets_per_address_letters(self):
        """261204: 같은 기기에 살아 있는 주소가 있는데 9일째 끊긴 세션은 주소별 편지를 받는다(요약에만 묻히지 않는다)."""
        srv = self.srv()
        ads = [f"role:b{i}" for i in range(10)]
        csv = "address,team,device,label\n" + "".join(f"{a},infra,big,\n" for a in ads)
        self.roster = self.write("roster2.csv", csv)
        self.sweep(srv, 0, alive=ads)
        gone = [(a, 0) for a in ads[:7]]
        live = ads[7:]
        day9 = 9 * 24 * 60
        self.sweep(srv, 181, gone=gone, alive=live)
        self.assertEqual(len(self.sent(srv)), 1)               # 방금 끊김 — 요약만
        self.sweep(srv, day9, gone=gone, alive=live)
        to = [g["to"][0] for g in self.sent(srv)]
        for a in ads[:7]:
            self.assertIn(a, to)                                # 9일째 끊긴 7곳 각자 편지
        self.assertEqual(len(self.sent(srv)), 1 + 1 + 7)        # 첫 요약 + 24시간 뒤 재요약 + 주소별 7

    def test_device_summary_repeats_every_24h_with_new_id(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:a1", "role:a2", "role:a3"])
        gone = [("role:a1", 0), ("role:a2", 0), ("role:a3", 0)]
        self.sweep(srv, 181, gone=gone)
        self.assertEqual(len(self.sent(srv)), 1)
        self.sweep(srv, 181 + 600, gone=gone)
        self.assertEqual(len(self.sent(srv)), 1)               # 24시간 안엔 다시 안 보낸다
        self.sweep(srv, 181 + 24 * 60 + 1, gone=gone)
        got = self.sent(srv)
        self.assertEqual(len(got), 2)
        self.assertNotEqual(got[0]["id"], got[1]["id"])         # 같은 id 면 서버가 중복으로 거른다
        self.assertTrue(got[1]["id"].endswith("-r1"))
        self.sweep(srv, 181 + 48 * 60 + 2, gone=gone)
        self.assertEqual(len(self.sent(srv)), 3)
        self.sweep(srv, 181 + 48 * 60 + 10, alive=["role:a1", "role:a2", "role:a3"])   # 회복하면 초기화
        d = self.state()["devices"]["dev2"]
        self.assertFalse(d.get("notified"))
        self.assertNotIn("repeats", d)

    def test_minority_down_on_big_device_stays_per_address(self):
        srv = self.srv()
        ads = [f"role:b{i}" for i in range(10)]
        csv = "address,team,device,label\n" + "".join(f"{a},infra,big,\n" for a in ads)
        self.roster = self.write("roster2.csv", csv)
        self.sweep(srv, 0, alive=ads)
        self.sweep(srv, 61, gone=[(a, 0) for a in ads[:4]], alive=ads[4:])   # 4/10 < 0.6
        self.assertEqual(sorted(g["to"][0] for g in self.sent(srv)), sorted(ads[:4]))

    def test_redirect_and_lead_options(self):
        """팀 게시판용: 대기할 사람이 없는 주소(중계기)의 편지는 다른 주소로, 기기 요약은 --lead 로."""
        srv = self.srv()
        ex = ["--redirect", "role:a1=role:m1", "--lead", "role:m2"]
        self.sweep(srv, 0, alive=["role:a1", "role:a2", "role:a3"], extra=ex)
        self.sweep(srv, 61, gone=[("role:a1", 0)], alive=["role:a2", "role:a3"], extra=ex)
        self.assertEqual([g["to"] for g in self.sent(srv)], [["role:m1"]])
        gone = [("role:a1", 0), ("role:a2", 0), ("role:a3", 0)]
        self.sweep(srv, 200, gone=gone, extra=ex)
        self.sweep(srv, 400, gone=gone, extra=ex)
        self.assertIn(["role:m2"], [g["to"] for g in self.sent(srv)])

    def test_partial_device_down_is_per_address(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:a1", "role:a2", "role:a3"])
        self.sweep(srv, 61, gone=[("role:a1", 0)], alive=["role:a2", "role:a3"])
        got = self.sent(srv)
        self.assertEqual([g["to"] for g in got], [["role:a1"]])

    def test_old_server_without_endpoint_does_nothing(self):
        srv = self.srv()
        srv.store.waiting = None
        code, out, _ = call(watch_guard.main, ["--roster", self.roster])
        self.assertEqual(code, 2)
        self.assertIn("/v0/admin/waiting", out)
        self.assertEqual(self.sent(srv), [])

    def test_unreachable_server_keeps_state_and_returns_1(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:solo"])
        before = self.state()
        code, out, _ = call(watch_guard.main, ["--roster", self.roster, "--server", "http://127.0.0.1:9",
                                               "--now", watch_guard.iso(at(500))])
        self.assertEqual(code, 1)
        self.assertEqual(self.state(), before)

    def test_dry_run_sends_nothing_and_saves_nothing(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:solo"])
        before = self.state()
        code, out, _ = self.sweep(srv, 90, gone=[("role:solo", 0)], extra=["--dry-run"])
        self.assertIn("[dry-run] → role:solo", out)
        self.assertEqual(self.sent(srv), [])
        self.assertEqual(self.state(), before)

    def test_post_failure_retries_next_time(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=["role:solo"])
        # 서버가 500 을 주면 notified 를 적지 않는다 — 다음 번에 다시
        srv.store.fail_next = 1
        srv.store.waiting = {"role:solo": {"waiting": 0, "last_wait_at": watch_guard.iso(at(0))}}
        call(watch_guard.main, ["--roster", self.roster, "--now", watch_guard.iso(at(70))])
        self.assertFalse(self.state()["addrs"]["role:solo"].get("notified"))
        self.assertEqual(self.sent(srv), [])
        call(watch_guard.main, ["--roster", self.roster, "--now", watch_guard.iso(at(80))])
        self.assertEqual(len(self.sent(srv)), 1)

    def test_same_down_has_stable_letter_id(self):
        """같은 끊김 시작 시각이면 id 가 같다 — 상태 저장이 실패해도 서버가 중복으로 거른다."""
        a = watch_guard.make_letter({"to": "role:x", "key": "addr-role:x", "subject": "s", "body": "b", "since": at(0)},
                                    type("A", (), {"sender": "proj:client-tools"}))
        b = watch_guard.make_letter({"to": "role:x", "key": "addr-role:x", "subject": "s", "body": "b", "since": at(0)},
                                    type("A", (), {"sender": "proj:client-tools"}))
        self.assertEqual(a["id"], b["id"])
        self.assertRegex(a["id"], bc.ID_RE.pattern)


class GuardLetterStatusTest(unittest.TestCase):
    """알림 편지는 done 으로 올라간다 — 받는 쪽은 여전히 안 읽은 편지로 깨고, 볼트 사본엔 status: done."""

    def test_letter_is_done_but_unread_on_real_server(self):
        sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
        from server.tests.helpers import LiveServer
        srv = LiveServer()
        self.addCleanup(srv.close)
        srv.store.create_board("role:x")
        tok = srv.store.issue_token("role:x")["token"]
        adm = srv.store.issue_token(admin=True, label="g")["token"]
        a = type("A", (), {"sender": "role:r26"})
        letter = watch_guard.make_letter({"to": "role:x", "key": "addr-role:x", "subject": "s", "body": "b",
                                          "since": at(0)}, a)
        self.assertEqual(letter["meta"], {"status": "done"})
        srv.store.create_board("role:r26")
        gt = srv.store.issue_token("role:r26")["token"]
        st, b = srv.req("POST", "/v0/letters", gt, letter)
        self.assertIn(st, (200, 201), b)
        st, b = srv.req("GET", "/v0/boards/role:x/letters?state=unread", tok)
        self.assertEqual(st, 200, b)
        self.assertIn(letter["id"], str(b))                       # 안 읽음으로 남아 감시가 깬다
        st, b = srv.req("GET", "/v0/export?since=0", adm)
        self.assertEqual(st, 200, b)
        md = [i["markdown"] for i in b["letters"] if i["id"] == letter["id"]][0]
        self.assertIn("status: done", md)
        self.assertNotIn("status: open", md)


class GuardEscalateTest(GuardBase):
    """죽은 주소엔 편지가 안 닿는다 — 팀장·기기 resource 에게 cc, 하루 넘으면 meta, 팀장 자신은 바로 meta."""
    ROSTER = ("address,team,device,label\n"
              "role:lead1,t,dev1,\nrole:r33@dev1,infra,dev1,\nrole:other,t,dev1,\n"
              "proj:w1,t,dev2,\nproj:w2,t,dev2,\nproj:w3,t,dev2,\nproj:w4,t,dev2,\nrole:r33@dev2,infra,dev2,\n")
    ALL = ["role:lead1", "role:r33@dev1", "role:other", "proj:w1", "proj:w2", "proj:w3", "proj:w4", "role:r33@dev2"]

    def setUp(self):
        super().setUp()
        self.roster = self.write("roster3.csv", self.ROSTER)
        d = os.path.dirname(self.write("teams/README.md", "| 팀 | 팀장 | 팀원 |\n|---|---|---|\n"
                                       "| 테스트 | `role:lead1` | `proj:w1` · `proj:w2` · `role:other` · ~~`proj:old`~~ |\n"))
        self.teams = os.path.join(d, "README.md")
        self.ex = ["--teams", self.teams]

    def run_to(self, srv, minutes, down):
        live = [a for a in self.ALL if a not in down]
        return self.sweep(srv, minutes, gone=[(a, 0) for a in down], alive=live, extra=self.ex)

    def test_1_member_letter_ccs_team_lead_and_device_resource(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=self.ALL, extra=self.ex)
        self.run_to(srv, 61, ["proj:w1"])
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["proj:w1"])
        self.assertEqual(sorted(got[0]["cc"]), ["role:lead1", "role:r33@dev2"])

    def test_2_escalates_to_meta_once_after_a_day(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=self.ALL, extra=self.ex)
        self.run_to(srv, 61, ["proj:w1"])
        self.run_to(srv, 600, ["proj:w1"])
        self.assertEqual(len(self.sent(srv)), 1)                # 하루 안엔 메타로 안 올린다
        self.run_to(srv, 24 * 60 + 5, ["proj:w1"])
        got = self.sent(srv)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[1]["to"], ["role:coordinator"])
        self.assertIn("proj:w1", got[1]["subject"])
        self.run_to(srv, 3 * 24 * 60, ["proj:w1"])
        self.assertEqual(len(self.sent(srv)), 2)                # 같은 끊김에 한 번만
        self.run_to(srv, 3 * 24 * 60 + 5, [])                   # 회복 → 초기화
        self.assertFalse(self.state()["addrs"]["proj:w1"].get("escalated"))

    def test_3_dead_team_lead_goes_straight_to_meta(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=self.ALL, extra=self.ex)
        self.run_to(srv, 61, ["role:lead1"])
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["role:coordinator"])
        self.assertIn("role:lead1", got[0]["cc"])               # 돌아오면 볼 수 있게
        self.assertIn("role:r33@dev1", got[0]["cc"])
        self.run_to(srv, 24 * 60 + 5, ["role:lead1"])
        self.assertEqual(len(self.sent(srv)), 1)                # 이미 meta 로 갔으니 다시 올리지 않는다

    def test_teams_parser_reads_real_shape(self):
        m, leads = watch_guard.load_teams(self.teams)
        self.assertEqual(leads, {"role:lead1"})
        self.assertEqual(m, {"proj:w1": "role:lead1", "proj:w2": "role:lead1", "role:other": "role:lead1"})




class GuardTeamManagedTest(GuardBase):
    """via=team 묶음 — 살아 있는 곳이 하나라도 있으면 개별 끊김은 팀 guard 몫(침묵), 하나도 없으면 중계기 다운 1통."""
    ROSTER = ("address,team,device,label,via\n"
              "proj:t1,tfm,dev3,,team\nproj:t2,tfm,dev3,,team\nrole:r33@dev3,infra,dev3,,team\n"
              "proj:plain,x,dev3,,\n")
    TEAM = ["proj:t1", "proj:t2", "role:r33@dev3"]

    def setUp(self):
        super().setUp()
        self.roster = self.write("roster4.csv", self.ROSTER)

    def test_one_alive_in_group_keeps_individual_down_silent(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=self.TEAM + ["proj:plain"])
        day = 24 * 60
        for m in (61, 600, 3 * day, 9 * day):
            self.sweep(srv, m, gone=[("proj:t1", 0), ("role:r33@dev3", 0)], alive=["proj:t2", "proj:plain"])
        self.assertEqual(self.sent(srv), [])                    # 9일 끊겨도 미러가 도는 묶음 — 팀 guard 판정을 따른다

    def test_no_alive_in_group_sends_one_relay_down_letter_then_repeats(self):
        srv = self.srv()
        self.sweep(srv, 0, alive=self.TEAM + ["proj:plain"])
        gone = [(a, 0) for a in self.TEAM]
        self.sweep(srv, 30, gone=gone, alive=["proj:plain"])
        self.assertEqual(self.sent(srv), [])                    # 한 시간 전
        self.sweep(srv, 61, gone=gone, alive=["proj:plain"])
        got = self.sent(srv)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["to"], ["role:lead"])
        self.assertIn("중계기", got[0]["subject"])
        for a in self.TEAM:
            self.assertIn(a, got[0]["body_md"])
        self.sweep(srv, 600, gone=gone, alive=["proj:plain"])
        self.assertEqual(len(self.sent(srv)), 1)                # 같은 끊김엔 하루 한 통
        self.sweep(srv, 61 + 24 * 60 + 1, gone=gone, alive=["proj:plain"])
        got = self.sent(srv)
        self.assertEqual(len(got), 2)
        self.assertNotEqual(got[0]["id"], got[1]["id"])
        self.sweep(srv, 61 + 24 * 60 + 10, alive=self.TEAM + ["proj:plain"])      # 회복
        self.assertNotIn("relay_notified", self.state()["devices"]["dev3"])


if __name__ == "__main__":
    unittest.main()
