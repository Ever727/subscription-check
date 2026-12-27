"""Local HTTP and attachment safeguards using a temporary V3 service."""
import base64
from contextlib import redirect_stdout
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app import LocalServer, main
from storage.v3 import V3Service
from tests.test_v3_service import fixture, ident, response, send


MATERIALS = Path(__file__).resolve().parents[1] / "docs" / "acceptance"


def attachment(path, **fields):
    encoded = base64.b64encode((MATERIALS / path).read_bytes()).decode("ascii")
    return {"name": "ORIGINAL-NAME" + Path(path).suffix, "data": encoded, **fields}


def start_data(preview, **extra):
    return {**{k: preview[k] for k in ("id", "revision", "preview_id")}, "consent": True, **extra}


def wait_for(jobs, token, expected="complete"):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        job = jobs.read(token)
        if job["status"] == expected:
            return job
        if job["status"] in ("error", "cancelled", "complete"):
            raise AssertionError(job["status"])
        time.sleep(0.005)
    raise AssertionError("job timed out")


class StartupTests(unittest.TestCase):
    def test_default_and_compatible_launchers_use_the_same_service(self):
        for flags, provider in (([], "deepseek"), (["--v3"], "deepseek"),
                                (["--provider", "paratera"], "paratera")):
            with self.subTest(flags=flags), patch("sys.argv", ["app.py", *flags]), \
                    patch.dict("os.environ", {}, clear=True), patch("app.LocalServer") as server, \
                    redirect_stdout(io.StringIO()):
                main()
                service, port = server.call_args.args
                self.assertIsInstance(service, V3Service)
                self.assertEqual(service.config()["provider"], provider)
                self.assertEqual(port, 8765)


class LocalHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.service = V3Service(Path(directory.name), demo_only=True)
        self.server = LocalServer(self.service, port=0)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 1)
        self.addCleanup(self.server.shutdown)

    def call(self, path, data=None, status=200, headers=None):
        conn = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request("GET" if data is None else "POST", path,
                         body=None if data is None else json.dumps(data),
                         headers={"Content-Type": "application/json", **(headers or {})})
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            raw = response.read()
            return json.loads(raw) if "application/json" in response.getheader("Content-Type") else raw
        finally:
            conn.close()

    def test_demo_roundtrip_through_the_only_execution_path(self):
        with patch("web_tools._request", side_effect=AssertionError), \
                patch("providers.deepseek.DeepSeek.complete", side_effect=AssertionError):
            self.assertTrue(self.call("/api/config")["demo_only"])
            self.call("/api/key", {"key": "synthetic-credential"}, 403)
            session = self.call("/api/new", {"temporary": True})
            data = {**fixture(session), "demo": False}
            self.call("/api/preview", data, 403)
            data["demo"] = True
            self.call("/api/chat", data, 404)
            self.call("/api/start", data, 400)
            p = self.call("/api/preview", data)
            token = self.call("/api/start", start_data(p))["job_id"]
            result = wait_for(self.service.jobs, token)["result"]
            self.assertEqual(self.call("/api/jobs/" + token)["result"], result)
            self.assertTrue(result["turns"][0]["demo"])
            self.assertIn("48", result["turns"][0]["result"]["answer"])
            self.assertEqual(self.call("/api/conversations")["conversations"], [])
            saved = self.call("/api/save", ident(result))
            self.assertEqual(self.call("/api/conversations/" + saved["id"]), saved)
            self.call("/api/delete", ident(saved))
            self.call("/api/jobs/" + token, status=404)

    def test_restrict_host_origin_media_and_files(self):
        self.assertIn(b"html", self.call("/"))
        self.call("/api/config", headers={"Host": "external.example"}, status=403)
        self.call("/api/new", {}, headers={"Origin": "https://outside.example"}, status=403)
        self.call("/api/new", {}, headers={"Content-Type": "text/plain"}, status=415)
        for path in ("/../app.py", "/vendor/pdfjs/legacy/build/pdf.mjs.map",
                     "/vendor/pdfjs/wasm/../../app.py", "/%2e%2e/hidden.js"):
            self.call(path, status=404)

    def test_private_materials_stay_local_when_search_is_not_authorized(self):
        data = fixture(self.call("/api/new", {}))
        data["scope"] = {"web": False, "topics": ["unused"], "domains": ["example.org"]}
        preview = self.call("/api/preview", data)
        self.assertEqual(preview["scope"]["topics"], [])
        self.assertEqual(preview["scope"]["domains"], [])
        self.assertEqual(preview["search_recipient"], "")

    def test_only_flattened_images_and_page_numbers(self):
        image = attachment("images/01-active.png")
        bad = base64.b64encode(base64.b64decode(image["data"]) + b"original").decode()
        data = fixture(self.call("/api/new", {}))
        for file in (attachment("scenarios/fixtures/subscription-plan.pdf"),
                     {**image, "data": bad}, {**image, "page": True}, {**image, "page": 0},
                     {**image, "name": "raw.jpg"}, attachment("scenarios/fixtures/subscription-plan.docx", page=1)):
            self.call("/api/preview", {**data, "attachments": [file]}, 400)

    def test_previewed_page_is_identical_in_both_model_calls(self):
        service = V3Service(self.service.history.path.parent, key="synthetic-credential")
        file = attachment("images/02-closed.png", page=7)
        data = {**ident(service.new()), "message": "页面显示什么？", "demo": False, "attachments": [file]}
        answers = [response("已关闭。〔E1〕"), response({"decision": "approve"})]
        with patch("model_api.ModelClient.request", side_effect=answers) as request:
            preview = service.preview(data)
            request.assert_not_called()
            page, = [d for d in preview["documents"] if d["kind"] == "image"]
            self.assertEqual(page["content"], "data:image/png;base64," + file["data"])
            self.assertEqual(page["page"], 7)
            session = send(service, preview)
        self.assertEqual(request.call_count, 2)
        for call in request.call_args_list:
            url, body = call.args
            self.assertEqual(url, preview["recipient"])
            self.assertNotIn("synthetic-credential", str(body))
            self.assertNotIn("ORIGINAL-NAME", str(body))
            parts = body["messages"][1]["content"]
            images = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
            self.assertEqual(images, [page["content"]])
        self.assertEqual(session["turns"][0]["result"]["citations"][0]["source_id"], page["id"])
        self.assertEqual(session["turns"][0]["materials"][0]["page"], 7)
