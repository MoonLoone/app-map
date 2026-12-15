#!/usr/bin/env python3
"""Serve an app-map on loopback with optional, user-triggered ADB deep links."""
import argparse
import hmac
import json
import re
import secrets
import shlex
import shutil
import subprocess
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

PARAM = re.compile(r"\{([A-Za-z][A-Za-z0-9_]*)\}")
MARKER = "/*__APP_MAP_ADB__*/null"
MAX_BODY = 32768
BLOCKED_SCHEMES = {"file", "content", "javascript", "data", "intent"}


def allowed_links(data):
    if data.get("meta", {}).get("platform") != "android":
        return {}
    result = {}
    for node in data.get("nodes", []):
        for link in node.get("deeplinks", []):
            uri = link.get("uri", "")
            if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://[^\s/?#]+", uri):
                continue
            if uri.split(":", 1)[0].lower() in BLOCKED_SCHEMES or any(c.isspace() for c in uri):
                continue
            optional = set(link.get("optionalParameters", [])) & set(PARAM.findall(uri))
            # If a URI is shared by several targets, require parameters unless all agree.
            result[uri] = result[uri] & optional if uri in result else optional
    return result


def resolve_uri(template, values, optional):
    names = set(PARAM.findall(template))
    if not isinstance(values, dict) or set(values) != names:
        raise ValueError("Неверный набор параметров диплинка")
    for name, value in values.items():
        if not isinstance(value, str) or len(value) > 4096 or (not value.strip() and name not in optional):
            raise ValueError("Укажите значение параметра " + name)
    # Omit only an explicitly optional whole query value. Preserve fixed query syntax.
    head, sep, fragment = template.partition("#")
    base, qsep, query = head.partition("?")
    if qsep:
        pairs = []
        for pair in query.split("&"):
            _, _, value = pair.partition("=")
            m = PARAM.fullmatch(value)
            if m and m[1] in optional and not values[m[1]].strip():
                continue
            pairs.append(pair)
        head = base + ("?" + "&".join(pairs) if pairs else "")
    uri = head + (sep + fragment if sep else "")
    return PARAM.sub(lambda m: quote(values[m[1]], safe=""), uri)


class Adb:
    def __init__(self, executable=None, runner=subprocess.run):
        self.executable = executable
        self.runner = runner

    def devices(self):
        exe = self.executable or shutil.which("adb")
        if not exe:
            return []
        try:
            proc = self.runner([exe, "devices", "-l"], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode:
            return []
        devices = []
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                model = next((x[6:].replace("_", " ") for x in parts[2:] if x.startswith("model:")), "")
                devices.append({"serial": parts[0], "model": model})
        return devices

    def open(self, serial, uri):
        if serial not in {d["serial"] for d in self.devices()}:
            raise ValueError("ADB-устройство отключено или не авторизовано")
        exe = self.executable or shutil.which("adb")
        if not exe:
            raise ValueError("ADB недоступен")
        # ADB shell invokes a remote shell. Quote the complete URI, not only host arguments.
        command = "am start -W -a android.intent.action.VIEW -d " + shlex.quote(uri)
        try:
            proc = self.runner([exe, "-s", serial, "shell", command], capture_output=True, text=True, timeout=25)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("Не удалось выполнить ADB: " + type(exc).__name__) from exc
        output = (proc.stdout + "\n" + proc.stderr).strip()
        if proc.returncode or re.search(r"(?im)^\s*(?:error:|exception|status:\s*(?:timeout|error))|unable to resolve", output):
            raise ValueError("Android не смог обработать диплинк")
        return {"ok": True}


class Bridge(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, html, port=0, adb=None):
        raw = Path(html).read_text(encoding="utf-8")
        if "const ADB_TOKEN = " + MARKER not in raw:
            raise ValueError("Пересоберите HTML новой версией app-map")
        data = json.JSONDecoder().raw_decode(raw.split("const DATA = ", 1)[1])[0]
        self.links = allowed_links(data)
        self.adb = adb or Adb()
        self.token = secrets.token_urlsafe(32)
        self.html = raw.replace("const ADB_TOKEN = " + MARKER, "const ADB_TOKEN = " + json.dumps(self.token), 1).encode("utf-8")
        super().__init__(("127.0.0.1", port), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.url = "http://" + self.host


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Do not log URLs, device identifiers, or parameter values.
        pass

    def send_data(self, status, content, kind="application/json; charset=utf-8"):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def authorized(self, post=False):
        return (self.headers.get("Host") == self.server.host
                and hmac.compare_digest(self.headers.get("X-App-Map-Token", ""), self.server.token)
                and (not post or self.headers.get("Origin") == self.server.url))

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send_data(403, {"error": "Invalid host"})
        if self.path == "/":
            return self.send_data(200, self.server.html, "text/html; charset=utf-8")
        if self.path == "/api/status":
            if not self.authorized():
                return self.send_data(403, {"error": "Forbidden"})
            return self.send_data(200, {"devices": self.server.adb.devices() if self.server.links else [],
                                        "links": sorted(self.server.links)})
        self.send_data(404, {"error": "Not found"})

    def do_POST(self):
        if self.path != "/api/open" or not self.authorized(post=True):
            return self.send_data(403, {"error": "Forbidden"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY or self.headers.get_content_type() != "application/json":
                raise ValueError("Неверный запрос")
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict):
                raise ValueError("Неверный запрос")
            template = request.get("template")
            if not isinstance(template, str) or template not in self.server.links:
                raise ValueError("Диплинк отсутствует на карте")
            serial = request.get("serial")
            if not isinstance(serial, str):
                raise ValueError("Выберите устройство")
            uri = resolve_uri(template, request.get("values"), self.server.links[template])
            result = self.server.adb.open(serial, uri)
        except (ValueError, TypeError) as exc:
            return self.send_data(400, {"error": str(exc)})
        self.send_data(200, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("map", type=Path, help="Каталог карты или app-map.html")
    parser.add_argument("--port", type=int, default=0, help="Локальный порт (по умолчанию свободный)")
    parser.add_argument("--open", action="store_true", help="Открыть браузер")
    args = parser.parse_args()
    html = args.map / "app-map.html" if args.map.is_dir() else args.map
    with Bridge(html, args.port) as server:
        print(server.url, flush=True)
        if args.open:
            webbrowser.open(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
