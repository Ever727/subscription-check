"""Exercise the production WSGI server with a temporary database and fake credentials."""
from contextlib import ExitStack
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from importlib.util import find_spec
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from tests.test_public_server import DOMAIN, ORIGIN

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(find_spec("waitress"), "install requirements-public.txt for the deployment smoke test")
class RailwaySmoke(unittest.TestCase):
    def test_railway_entrypoint(self):
        # Check the requested bind address but actually listen only on loopback.
        program = """
import waitress
from public_trial.__main__ import main
serve = waitress.serve
def loopback(app, **kw):
    assert kw["host"] == "0.0.0.0"
    kw["host"] = "127.0.0.1"
    serve(app, **kw)
waitress.serve = loopback
main()
"""
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "trial" / "usage.sqlite3"
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            env = {key: os.environ[key] for key in ("PATH", "PYTHONPATH", "SYSTEMROOT") if key in os.environ}
            env.update(PORT=str(port), PUBLIC_USAGE_DB=str(db), RAILWAY_PUBLIC_DOMAIN=DOMAIN,
                       RAILWAY_ENVIRONMENT_ID="test", SUBSCRIPTION_TRIAL_API_KEY="trial-fixture-key")
            p = subprocess.Popen([sys.executable, "-B", "-c", program], cwd=ROOT, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                deadline = monotonic() + 6
                while True:
                    try:
                        conn.connect()
                        break
                    except OSError:
                        if p.poll() is not None or monotonic() > deadline:
                            self.fail("Waitress did not start")
                        sleep(.03)
                cookies = SimpleCookie()

                def fetch(path, payload=None, host=DOMAIN, status=200):
                    headers = {"Host": host, "X-Real-IP": "192.0.2.8", "X-Forwarded-Proto": "https",
                               "Cookie": "; ".join(k + "=" + v.value for k, v in cookies.items())}
                    if payload is not None:
                        headers.update({"Origin": ORIGIN, "Content-Type": "application/json"})
                        payload = json.dumps(payload).encode()
                    conn.request("GET" if payload is None else "POST", path, payload, headers)
                    reply = conn.getresponse()
                    raw = reply.read()
                    self.assertEqual(reply.status, status, raw[:200])
                    self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                    self.assertNotIn(b"trial-fixture-key", raw)
                    for name, value in reply.getheaders():
                        if name.lower() == "set-cookie":
                            cookies.load(value)
                    return json.loads(raw) if "application/json" in reply.getheader("Content-Type") else raw

                self.assertTrue(fetch("/healthz", host="healthcheck.railway.app")["ok"])
                self.assertFalse(cookies)
                # Simulate two browsers fetching assets behind a keep-alive
                # proxy. A new request must still have a free connection.
                with ExitStack() as stack:
                    for index in range(19):
                        peer = HTTPConnection("127.0.0.1", port, timeout=3)
                        stack.callback(peer.close)
                        peer.request("GET", "/mark.svg" if index < 18 else "/api/config",
                                     headers={"Host": DOMAIN})
                        reply = peer.getresponse()
                        self.assertEqual(reply.status, 200)
                        reply.read()
                        self.assertFalse(reply.will_close)
                fetch("/api/config", host="elsewhere.example.org", status=403)
                for asset in ("/", "/app.js", "/public.js", "/mark.svg", "/trial.css"):
                    self.assertTrue(fetch(asset))
                if (ROOT / "node_modules/pdfjs-dist").is_dir():
                    for script in ("pdf.mjs", "pdf.worker.mjs"):
                        self.assertGreater(len(fetch("/vendor/pdfjs/legacy/build/" + script)), 10000)
                for path in ("/trial.html", "/trial.js", "/private-data/model-profiles.json", "/.env"):
                    fetch(path, status=404)
                self.assertEqual(fetch("/api/config")["cloud_model"]["mode"], "hosted")
                self.assertTrue(cookies["__Host-sub-sid"]["secure"])
                chat = fetch("/api/new", {})
                preview = fetch("/api/preview", {"id": chat["id"], "revision": chat["revision"],
                                "message": "帮我查一下 B 站大会员的取消和退款条件", "auto_web": True})
                self.assertTrue(preview["scope"]["auto"] and preview["search_recipient"])
                self.assertFalse(preview["scope"]["web"])
                fetch("/api/discard", {"id": chat["id"], "preview_id": preview["preview_id"]})
                fetch("/api/cloud/clear", {})
                self.assertTrue(db.is_file() and Path(str(db) + ".salt").is_file())
            finally:
                conn.close()
                if p.poll() is None:
                    p.terminate()
                out = p.communicate(timeout=5)[0]
                self.assertNotIn(b"trial-fixture-key", out)
                self.assertNotIn("大会员".encode(), out)
                self.assertIn(ORIGIN.encode(), out)
