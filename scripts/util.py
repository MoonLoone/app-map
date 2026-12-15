"""Общие мелочи для скриптов app-map: консоль, пути, scope. Только стандартная библиотека, Python 3.8+."""

import os
import sys

SCHEMA_VERSION = "1.7"


def setup_console():
    """Вывод в UTF-8 на любой ОС: в Windows консоль и перехваченный вывод часто в cp1251/cp866."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def norm_scope(scopes):
    """Пути scope в виде a/b/c: принимает и обратные слэши Windows, и ./ в начале."""
    if not scopes:
        return scopes
    out = []
    for s in scopes:
        s = s.replace("\\", "/").strip()
        while s.startswith("./"):
            s = s[2:]
        out.append(s.strip("/") or s)
    return out


def relpath(path, root):
    """Путь относительно корня с прямыми слэшами; если это невозможно (другой диск в Windows) — абсолютный."""
    try:
        return os.path.relpath(path, root).replace(os.sep, "/")
    except ValueError:
        return os.path.abspath(path).replace(os.sep, "/")
