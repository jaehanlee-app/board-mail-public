import json
import pathlib
import tempfile
import threading
import urllib.error
import urllib.request

from server import app

ROOT = pathlib.Path(__file__).resolve().parents[2]


class LiveServer:
    """임시 DB 로 실제 HTTP 서버를 띄운다."""

    def __init__(self, db_path=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = db_path or str(pathlib.Path(self.tmp.name) / "t.sqlite3")
        self.start()

    def start(self):
        self.srv = app.make_server("127.0.0.1", 0, self.db, quiet=True)
        self.store = self.srv.store
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.store.close()

    def close(self):
        self.stop()
        self.tmp.cleanup()

    def req(self, method, path, token=None, body=None, raw=False):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        r = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=40) as resp:
                payload = resp.read().decode("utf-8")
                status = resp.status
        except urllib.error.HTTPError as e:
            payload = e.read().decode("utf-8")
            status = e.code
        if raw:
            return status, payload
        return status, json.loads(payload) if payload else None
