"""요청 수·지연 집계 → Prometheus 텍스트(/metrics). 표준 라이브러리만."""
import threading
import time

BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.started = time.time()
        self.requests = {}       # (method, route, status) -> n
        self.lat = {}            # (method, route) -> [bucket counts..., sum, count]
        self.inflight = 0

    def observe(self, method, route, status, seconds):
        with self.lock:
            k = (method, route, str(status))
            self.requests[k] = self.requests.get(k, 0) + 1
            h = self.lat.get((method, route))
            if h is None:
                h = self.lat[(method, route)] = [0] * len(BUCKETS) + [0.0, 0]
            for i, b in enumerate(BUCKETS):
                if seconds <= b:
                    h[i] += 1
            h[-2] += seconds
            h[-1] += 1

    def snapshot(self):
        with self.lock:
            return dict(self.requests), {k: list(v) for k, v in self.lat.items()}

    def summary(self):
        """JSON 용 요약: 경로별 요청 수·평균·대략 p50/p95(구간 경계)."""
        reqs, lat = self.snapshot()
        out = {}
        for (m, r), h in sorted(lat.items()):
            n = h[-1]

            def q(p):
                want = p * n
                for i, b in enumerate(BUCKETS):
                    if h[i] >= want:
                        return b
                return None
            out["%s %s" % (m, r)] = {
                "count": n, "avg_ms": round(h[-2] / n * 1000, 2) if n else None,
                "p50_le_s": q(0.5), "p95_le_s": q(0.95),
                "errors": sum(v for (mm, rr, s), v in reqs.items()
                              if mm == m and rr == r and s[0] in "45")}
        return out

    def render(self, gauges):
        """gauges: {이름: (도움말, 값)}"""
        reqs, lat = self.snapshot()
        lines = ["# HELP board_mail_requests_total HTTP 요청 수",
                 "# TYPE board_mail_requests_total counter"]
        for (m, r, s), v in sorted(reqs.items()):
            lines.append('board_mail_requests_total{method="%s",route="%s",status="%s"} %d'
                         % (m, r, s, v))
        lines += ["# HELP board_mail_request_seconds HTTP 처리 시간(긴 폴링 대기 포함)",
                  "# TYPE board_mail_request_seconds histogram"]
        for (m, r), h in sorted(lat.items()):
            lab = 'method="%s",route="%s"' % (m, r)
            for i, b in enumerate(BUCKETS):
                lines.append('board_mail_request_seconds_bucket{%s,le="%s"} %d' % (lab, b, h[i]))
            lines.append('board_mail_request_seconds_bucket{%s,le="+Inf"} %d' % (lab, h[-1]))
            lines.append("board_mail_request_seconds_sum{%s} %.6f" % (lab, h[-2]))
            lines.append("board_mail_request_seconds_count{%s} %d" % (lab, h[-1]))
        for name, (help_, val) in gauges.items():
            lines.append("# HELP board_mail_%s %s" % (name, help_))
            lines.append("# TYPE board_mail_%s gauge" % name)
            lines.append("board_mail_%s %s" % (name, val))
        return "\n".join(lines) + "\n"
