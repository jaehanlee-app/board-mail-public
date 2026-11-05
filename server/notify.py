"""푸시 알림 훅 — 새 편지가 올라오면 ntfy 로 알린다. **기본 꺼짐.**

켜는 법: 서버를 `--ntfy-config <파일>` (또는 환경변수 BOARD_MAIL_NTFY_CONFIG) 로 띄운다.
설정 파일(JSON, chmod 600 — 주제 이름도 아는 사람은 구독할 수 있으니 비밀처럼 다룬다):

    {
      "server": "https://ntfy.sh",          // 자체 ntfy 면 그 주소 (예: http://dev1:2586)
      "topic": "<추측하기 어려운 주제 이름>",
      "token": "",                          // ntfy 접근 토큰(선택). 파일에만 둔다
      "boards": ["user"],                   // 이 주소 앞(to·cc) 편지만. "*" = 전부, "all" = 방송
      "min_impact": "",                     // "high" 면 high 만, "medium" 이면 medium 이상
      "detail": "subject",                  // "subject" = 보낸이·제목, "minimal" = 「새 편지 1통」만
      "click": "http://dev1:8787/web/",      // 알림을 누르면 열 폰 웹 주소(선택). #/l/<id> 가 붙는다
      "max_per_minute": 30,                 // 넘치면 묶어서 「외 n통」
      "timeout": 5
    }

- 편지 저장과 따로 돈다(대기열 + 일꾼 스레드). ntfy 가 죽어도 편지 올리기는 늦어지지 않는다.
- 실패하면 3번까지 다시 시도하고 버린다(편지는 게시판에 있으니 알림만 빠진다).
- 제목은 올리기 때 이미 마스킹된 것이다. 본문은 보내지 않는다.
- 아이폰 메타데이터가 외부(ntfy.sh → APNs)를 지나는 것이 걸리면 "detail": "minimal" 과
  자체 ntfy 서버를 쓴다(SPEC 「푸시」 결정 사항).
"""
import json
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

IMPACT_RANK = {"": 0, "low": 1, "medium": 2, "high": 3}


class ConfigError(ValueError):
    pass


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ConfigError("ntfy 설정은 JSON 객체여야 한다")
    server = str(cfg.get("server") or "https://ntfy.sh").rstrip("/")
    topic = str(cfg.get("topic") or "")
    if cfg.get("url"):                       # 폰 웹 다리와 같은 꼴: "https://ntfy.sh/<주제>"
        u = str(cfg["url"]).rstrip("/")
        server, _, topic = u.rpartition("/")
    if not topic or "/" in topic:
        raise ConfigError("ntfy topic 이 비었거나 / 가 들어 있다")
    if not urllib.parse.urlsplit(server).scheme in ("http", "https"):
        raise ConfigError("ntfy server 는 http(s) 주소")
    boards = cfg.get("boards", ["user"])
    if isinstance(boards, str):
        boards = [boards]
    detail = cfg.get("detail", "subject")
    if detail not in ("subject", "minimal"):
        raise ConfigError("detail 은 subject 또는 minimal")
    mi = cfg.get("min_impact", "") or ""
    if mi not in IMPACT_RANK:
        raise ConfigError("min_impact 는 low/medium/high 또는 빈 값")
    return {
        "server": server, "topic": topic, "token": str(cfg.get("token") or ""),
        "boards": [str(b) for b in boards], "min_impact": mi, "detail": detail,
        "click": str(cfg.get("click") or ""),
        "max_per_minute": int(cfg.get("max_per_minute", 30)),
        "timeout": float(cfg.get("timeout", 5)),
    }


class NtfyNotifier:
    """store.listeners 에 붙는 훅. `notifier(letter_info)` 로 부른다."""

    def __init__(self, cfg, opener=None):
        self.cfg = cfg
        self.q = queue.Queue(maxsize=1000)
        self.sent = 0
        self.failed = 0
        self.dropped = 0
        self.suppressed = 0
        self.enqueued = 0
        self.processed = 0
        self._window = []          # 최근 1분 발송 시각
        self._opener = opener or urllib.request.urlopen
        self._stop = threading.Event()
        self.th = threading.Thread(target=self._run, name="ntfy", daemon=True)
        self.th.start()

    # --- 고르기 ---------------------------------------------------------------
    def wants(self, info):
        if IMPACT_RANK.get(info.get("impact", ""), 0) < IMPACT_RANK[self.cfg["min_impact"]]:
            return False
        boards = self.cfg["boards"]
        if "*" in boards:
            return True
        rcpt = set(info.get("to", [])) | set(info.get("cc", []))
        stems = {b.split(":", 1)[-1] for b in boards}
        if "all" in rcpt:
            return "all" in boards
        return bool(rcpt & set(boards)) or bool(rcpt & stems)

    def __call__(self, info):
        if not self.wants(info):
            return
        try:
            self.q.put_nowait(info)
            self.enqueued += 1
        except queue.Full:
            self.dropped += 1

    # --- 보내기 ---------------------------------------------------------------
    def message(self, info, extra=0):
        """폰 웹 다리(web/tools/ntfy_bridge.py)와 같은 꼴 — 폰 웹이 똑같이 다룬다."""
        c = self.cfg
        imp = info.get("impact", "")
        if c["detail"] == "minimal":
            title = "board-mail"
            text = "새 편지 1통" + (" (외 %d통)" % extra if extra else "")
        else:
            title = ("[%s] " % imp if imp else "") + (info.get("subject") or "(제목 없음)")
            text = "%s → %s" % (info.get("from", "?"), ", ".join(info.get("to", [])))
            if extra:
                text += " (외 %d통)" % extra
        msg = {"topic": c["topic"], "title": title[:200], "message": text[:1000],
               "priority": 4 if imp == "high" else 3,
               "tags": ["envelope"] + (["warning"] if imp == "high" else [])}
        if c["click"]:
            msg["click"] = (c["click"].split("#")[0] + "#/l/"
                            + urllib.parse.quote(info["id"], safe=""))
        return msg

    def _post(self, msg):
        c = self.cfg
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if c["token"]:
            headers["Authorization"] = "Bearer " + c["token"]
        req = urllib.request.Request(c["server"] + "/", data=data, headers=headers, method="POST")
        with self._opener(req, timeout=c["timeout"]) as r:
            if r.status >= 300:
                raise urllib.error.HTTPError(req.full_url, r.status, "ntfy", r.headers, None)

    def _allowed(self):
        now = time.monotonic()
        self._window = [t for t in self._window if now - t < 60]
        if len(self._window) >= self.cfg["max_per_minute"]:
            return False
        self._window.append(now)
        return True

    def _run(self):
        while not self._stop.is_set():
            try:
                info = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if info is None:
                break
            try:
                self._handle(info)
            finally:
                self.processed += 1

    def _handle(self, info):
        if not self._allowed():
            self.suppressed += 1
            return
        extra, self.suppressed = self.suppressed, 0
        msg = self.message(info, extra)
        for attempt in range(3):
            try:
                self._post(msg)
                self.sent += 1
                break
            except Exception:
                if attempt == 2:
                    self.failed += 1
                else:
                    time.sleep(0.5 * (2 ** attempt))

    def flush(self, timeout=10):
        """시험용: 넣은 것을 다 처리할 때까지 기다린다."""
        t0 = time.monotonic()
        while self.processed < self.enqueued and time.monotonic() - t0 < timeout:
            time.sleep(0.02)

    def stop(self):
        self._stop.set()
        try:
            self.q.put_nowait(None)
        except queue.Full:
            pass
        self.th.join(2)

    def status(self):
        return {"enabled": True, "server": self.cfg["server"], "sent": self.sent,
                "failed": self.failed, "dropped": self.dropped, "queued": self.q.qsize()}
