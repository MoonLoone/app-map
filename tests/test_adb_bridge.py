import json
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import serve


class AdbTests(unittest.TestCase):
    def test_missing_adb(self):
        with patch("serve.shutil.which", return_value=None):
            self.assertEqual(serve.Adb().devices(), [])

    def test_devices_only_ready(self):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, "List of devices attached\nready device model:Pixel_7\nunauth unauthorized\noff offline\n", "")
        self.assertEqual(serve.Adb("adb", run).devices(), [{"serial":"ready","model":"Pixel 7"}])

    def test_open_quotes_remote_shell_and_selects_device(self):
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            if args[1] == "devices":
                return subprocess.CompletedProcess(args, 0, "ready device\n", "")
            return subprocess.CompletedProcess(args, 0, "Status: ok", "")
        adb = serve.Adb("adb", run)
        uri = "myapp://tasks?title=a&b='$(bad)'"
        self.assertTrue(adb.open("ready", uri)["ok"])
        self.assertEqual(calls[-1][:4], ["adb","-s","ready","shell"])
        self.assertEqual(shlex.split(calls[-1][4])[-1], uri)
        with self.assertRaises(ValueError):
            adb.open("offline", uri)

    def test_am_error_zero_exit(self):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, "ready device\n" if args[1] == "devices" else "Error: Activity not started", "")
        with self.assertRaises(ValueError):
            serve.Adb("adb", run).open("ready", "myapp://tasks")

    def test_encode_and_omit_optional(self):
        self.assertEqual(serve.resolve_uri("myapp://tasks?title={title}&id={id}&fixed=yes", {"title":"", "id":"a&b /"}, {"title"}), "myapp://tasks?id=a%26b%20%2F&fixed=yes")
        self.assertEqual(serve.resolve_uri("myapp://tasks?title={title}", {"title":""}, {"title"}), "myapp://tasks")
        with self.assertRaises(ValueError):
            serve.resolve_uri("myapp://tasks?id={id}", {"id":""}, set())
        with self.assertRaises(ValueError):
            serve.resolve_uri("myapp://tasks", {"id":"1"}, set())

    def test_ios_and_blocked_schemes(self):
        data = {"meta":{"platform":"ios"},"nodes":[{"deeplinks":[{"uri":"myapp://tasks"}]}]}
        self.assertFalse(serve.allowed_links(data))
        data["meta"]["platform"] = "android"
        data["nodes"][0]["deeplinks"].append({"uri":"file://etc/passwd"})
        self.assertEqual(serve.allowed_links(data), {"myapp://tasks":set()})


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "app-map.html"
        data = {"meta":{"platform":"android"},"nodes":[{"deeplinks":[{"uri":"myapp://tasks?id={id}"}]}]}
        path.write_text("const DATA = " + json.dumps(data) + "; const ADB_TOKEN = " + serve.MARKER + ";", encoding="utf-8")
        class FakeAdb:
            ready = True
            calls = []
            def devices(self):
                return [{"serial":"ready","model":"Test"}] if self.ready else []
            def open(self, serial, uri):
                if serial not in {d["serial"] for d in self.devices()}:
                    raise ValueError("offline")
                self.calls.append((serial, uri))
                return {"ok":True}
        self.adb = FakeAdb()
        self.server = serve.Bridge(path, adb=self.adb)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, path, payload=None, token=True, origin=None, host=None):
        headers = {}
        if token:
            headers["X-App-Map-Token"] = self.server.token
        if host:
            headers["Host"] = host
        if payload is not None:
            headers["Content-Type"] = "application/json"
            headers["Origin"] = self.server.url if origin is None else origin
        req = Request(self.server.url + path, headers=headers, data=None if payload is None else json.dumps(payload).encode())
        with urlopen(req, timeout=3) as r:
            return json.load(r)

    def payload(self, **kwargs):
        return dict({"template":"myapp://tasks?id={id}", "serial":"ready", "values":{"id":"1"}}, **kwargs)

    def test_status_and_open(self):
        self.assertEqual(self.request("/api/status")["devices"][0]["serial"], "ready")
        self.assertTrue(self.request("/api/open", self.payload())["ok"])
        self.assertEqual(self.adb.calls, [("ready","myapp://tasks?id=1")])
        self.adb.ready = False
        self.assertEqual(self.request("/api/status")["devices"], [])
        with self.assertRaises(HTTPError):
            self.request("/api/open", self.payload())

    def test_unauthorized_and_unknown_uri(self):
        for kw in ({"token":False}, {"origin":"https://example.org"}, {"host":"example.org"}):
            with self.assertRaises(HTTPError):
                self.request("/api/open", self.payload(), **kw)
        with self.assertRaises(HTTPError):
            self.request("/api/open", self.payload(template="other://tasks",values={}))
        self.assertEqual(self.adb.calls, [])


if __name__ == "__main__":
    unittest.main()
