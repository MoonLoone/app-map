#!/usr/bin/env python3
"""Capture real device screenshots for the screens in a generated app-map HTML.

Capture and visual confirmation are separate operations. This script does not
infer an application's current screen from an Activity, or navigate on its own.
"""
import argparse
import base64
import datetime
import hashlib
import json
import re
import struct
import subprocess
import uuid
import zlib
from pathlib import Path

MANIFEST = "screenshots/manifest.json"
MAX_PNG = 16 * 1024 * 1024
MAX_TOTAL = 160 * 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n"


def timestamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def targets(data):
    return {n["id"]: n for n in data["nodes"] if n.get("kind") in ("screen", "dialog")}


def graph_key(data):
    m = data["meta"]
    value = {
        "meta": {k: m.get(k) for k in ("commit", "branch", "factsHash", "scope", "platform", "profile")},
        "nodes": sorted((n["id"], n.get("cls"), n.get("title")) for n in targets(data).values()),
        "edges": sorted(json.dumps({k: e.get(k) for k in ("from", "to", "type", "cond", "label")}, sort_keys=True)
                        for e in data["edges"]),
    }
    return digest(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def read_html(directory):
    raw = (Path(directory) / "app-map.html").read_text(encoding="utf-8")
    return json.JSONDecoder().raw_decode(raw.split("const DATA = ", 1)[1])[0]


def png_size(data):
    """Validate the PNG container (including CRC, dimensions and image chunks)."""
    if len(data) > MAX_PNG or not data.startswith(PNG):
        raise ValueError("Ожидается PNG с устройства (не более 16 МиБ)")
    pos, size, image = 8, None, False
    while pos + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        end = pos + 12 + length
        if end > len(data):
            break
        chunk = data[pos + 8:end - 4]
        crc = struct.unpack(">I", data[end - 4:end])[0]
        if zlib.crc32(kind + chunk) & 0xffffffff != crc:
            break
        if pos == 8:
            if kind != b"IHDR" or length != 13:
                break
            size = struct.unpack(">II", chunk[:8])
            if not all(0 < x <= 16384 for x in size):
                break
        if kind == b"IDAT" and length:
            image = True
        if kind == b"IEND" and length == 0 and image and size and end == len(data):
            return size
        pos = end
    raise ValueError("Повреждённый или неполный PNG")


def save(directory, manifest):
    path = Path(directory) / MANIFEST
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load(directory, data):
    path = Path(directory) / MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("graphKey") != graph_key(data):
        raise ValueError("Карта изменилась: начните новый сеанс скриншотов")
    if not re.fullmatch(r"[a-f0-9]{32}", manifest.get("session", "")):
        raise ValueError("Некорректный идентификатор сеанса")
    return manifest


def init(directory, data, reset=False):
    path = Path(directory) / MANIFEST
    if path.exists() and not reset:
        return load(directory, data)
    m = {"graphKey": graph_key(data), "session": uuid.uuid4().hex,
         "platform": data["meta"].get("platform"), "entries": {}}
    save(directory, m)
    return m


def entry_path(directory, manifest, screen):
    return Path(directory) / "screenshots" / manifest["session"] / (digest(screen.encode()) + ".png")


def capture_device(platform, device):
    if platform == "android":
        if not device or device.startswith("-"):
            raise ValueError("Укажите serial готового Android-устройства")
        cmd = ["adb", "-s", device, "exec-out", "screencap", "-p"]
        return subprocess.run(cmd, check=True, capture_output=True, timeout=25).stdout
    if platform == "ios":
        if not device or not re.fullmatch(r"[a-fA-F0-9-]{36}", device):
            raise ValueError("Укажите UDID запущенного iOS Simulator")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "screen.png"
            subprocess.run(["xcrun", "simctl", "io", device, "screenshot", str(path)],
                           check=True, capture_output=True, timeout=25)
            return path.read_bytes()
    raise ValueError("Поддерживаются Android (ADB) и iOS Simulator (simctl)")


def capture(directory, data, screen, device, runner=capture_device):
    if screen not in targets(data):
        raise ValueError("Экран отсутствует в HTML")
    m = load(directory, data)
    png = runner(m["platform"], device)
    size = png_size(png)
    path = entry_path(directory, m, screen)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    row = {"status": "pending", "file": path.relative_to(directory).as_posix(),
           "sha256": digest(png), "width": size[0], "height": size[1],
           "device": device, "capturedAt": timestamp()}
    m["entries"][screen] = row
    save(directory, m)
    return path, row


def verified_bytes(directory, manifest, screen, row):
    path = entry_path(directory, manifest, screen)
    expected = Path(directory).resolve() / "screenshots" / manifest["session"]
    if path.resolve() != expected / path.name:
        raise ValueError("Некорректный путь PNG")
    if row.get("file") != path.relative_to(directory).as_posix():
        raise ValueError("Путь PNG не совпадает с экраном")
    if path.stat().st_size > MAX_PNG:
        raise ValueError("PNG слишком большой")
    data = path.read_bytes()
    if digest(data) != row.get("sha256") or png_size(data) != (row.get("width"), row.get("height")):
        raise ValueError("PNG изменился после захвата")
    return data


def confirm(directory, data, screen, sha256, evidence):
    m = load(directory, data)
    row = m["entries"].get(screen)
    if screen not in targets(data) or not row or row["status"] != "pending":
        raise ValueError("Сначала снимите кадр для этого экрана")
    if not evidence.strip() or sha256 != row["sha256"]:
        raise ValueError("Подтвердите именно просмотренный кадр и укажите признаки экрана")
    verified_bytes(directory, m, screen, row)
    if any(k != screen and v.get("status") == "verified" and v.get("sha256") == sha256
           for k, v in m["entries"].items()):
        raise ValueError("Идентичный кадр уже подтверждён для другого экрана")
    row.update(status="verified", evidence=evidence, confirmedAt=timestamp())
    save(directory, m)


def skip(directory, data, screen, reason):
    if screen not in targets(data) or not reason.strip():
        raise ValueError("Укажите экран из HTML и причину")
    m = load(directory, data)
    path = entry_path(directory, m, screen)
    if path.is_file():
        path.unlink()
    m["entries"][screen] = {"status": "skipped", "reason": reason}
    save(directory, m)


def apply(directory, data):
    """Return only verified image bytes for HTML and separate diagnostic metadata."""
    directory = Path(directory)
    m = load(directory, data) if (directory / MANIFEST).exists() else {"entries": {}}
    images, metadata, missing = {}, {}, {}
    total = 0
    hashes = set()
    for screen in targets(data):
        row = m["entries"].get(screen, {})
        if row.get("status") != "verified":
            missing[screen] = row.get("reason") or ("Кадр не подтверждён" if row else "Кадр не получен")
            continue
        try:
            if not isinstance(row.get("evidence"), str) or not row["evidence"].strip():
                raise ValueError("Нет подтверждения соответствия экрану")
            raw = verified_bytes(directory, m, screen, row)
            if row["sha256"] in hashes:
                raise ValueError("Повтор кадра другого экрана")
            if total + len(raw) > MAX_TOTAL:
                raise ValueError("Превышен общий лимит PNG")
            total += len(raw)
            hashes.add(row["sha256"])
        except (OSError, ValueError) as exc:
            missing[screen] = str(exc)
            continue
        images[screen] = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
        metadata[screen] = dict(row)
    return images, metadata, missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("plan"); p.add_argument("--reset", action="store_true")
    p = sub.add_parser("capture"); p.add_argument("--screen", required=True); p.add_argument("--device", required=True)
    p = sub.add_parser("confirm"); p.add_argument("--screen", required=True); p.add_argument("--sha256", required=True); p.add_argument("--evidence", required=True)
    p = sub.add_parser("skip"); p.add_argument("--screen", required=True); p.add_argument("--reason", required=True)
    sub.add_parser("status")
    args = parser.parse_args()
    directory = args.directory.resolve()
    try:
        data = read_html(directory)
        if args.action == "plan":
            init(directory, data, args.reset)
        elif args.action == "capture":
            path, row = capture(directory, data, args.screen, args.device)
            print(json.dumps({"path": str(path), "sha256": row["sha256"], "status": "pending"}, ensure_ascii=False))
            return 0
        elif args.action == "confirm":
            confirm(directory, data, args.screen, args.sha256, args.evidence)
        elif args.action == "skip":
            skip(directory, data, args.screen, args.reason)
        m = load(directory, data)
        print(json.dumps([{"id": k, "title": n.get("title"), "status": m["entries"].get(k, {}).get("status", "missing"),
                           "deeplinks": [d["uri"] for d in n.get("deeplinks", [])]}
                          for k, n in targets(data).items()], ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print("ОШИБКА:", exc)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
