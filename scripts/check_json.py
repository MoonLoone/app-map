#!/usr/bin/env python3
"""Проверка JSON-файла (анкета профиля, ответы пакета). Одинаково работает в Windows, macOS и Linux.

    python3 .gigacode/skills/app-map/scripts/check_json.py build/app-map/tasks/work/batch_01.answers.json

Печатает OK или место ошибки (строка и столбец).
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import util  # noqa: E402


def main():
    util.setup_console()
    if len(sys.argv) < 2:
        print("ОШИБКА: укажи путь к JSON-файлу")
        return 2
    bad = 0
    for path in sys.argv[1:]:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except OSError as e:
            print(f"{path}: ОШИБКА: файл не читается ({e})")
            bad += 1
            continue
        except ValueError as e:
            print(f"{path}: ОШИБКА: неверный JSON — {e}")
            bad += 1
            continue
        if not isinstance(data, dict):
            print(f"{path}: ОШИБКА: ожидался объект {{...}}")
            bad += 1
            continue
        print(f"{path}: OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
