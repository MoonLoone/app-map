#!/usr/bin/env python3
"""Шаг 4 скилла app-map: подготовка пакетов заданий для модели.

Запуск из корня репозитория:
    python3 .gigacode/skills/app-map/scripts/prepare.py build/app-map/tasks

Создаёт в <каталог>/work/ пары файлов:
    batch_01.md            — задания с фрагментами кода (читать)
    batch_01.answers.json  — шаблон ответов (заполнить)
Модель читает только эти файлы. Код проекта открывать не нужно.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import util  # noqa: E402
import history  # noqa: E402
import navmodel  # noqa: E402

BATCH_SIZE = 10
TITLE_MAX = 40
DESC_MAX = 160
LABEL_MAX = 30


def read_lines(root, rel):
    try:
        with open(os.path.join(root, rel), encoding="utf-8", errors="ignore") as fh:
            return fh.read().split("\n")
    except OSError:
        return []


def snippet(lines, line, before, after):
    if not lines:
        return "(файл не прочитан)"
    a = max(1, line - before)
    b = min(len(lines), line + after)
    return "\n".join(f"{i:>5}| {lines[i - 1]}" for i in range(a, b + 1))


FENCES = {".kt": "kotlin", ".java": "java", ".swift": "swift", ".xml": "xml"}


def fence(path):
    return FENCES.get(os.path.splitext(path)[1], "")


def kdoc_above(lines, line):
    """Документирующий комментарий (/** */ или ///) и аннотации над объявлением (строка line)."""
    if not lines:
        return ""
    i = line - 2
    while i >= 0 and (lines[i].strip().startswith("@") or not lines[i].strip()):
        i -= 1
    if i >= 0 and lines[i].strip().startswith("///"):
        end = i
        while i >= 0 and lines[i].strip().startswith("///"):
            i -= 1
        return "\n".join(lines[i + 1:end + 1])
    if i < 0 or not lines[i].strip().endswith("*/"):
        return ""
    end = i
    while i >= 0 and "/**" not in lines[i]:
        i -= 1
    if i < 0:
        return ""
    out = []
    for l in lines[i:end + 1]:
        if l.strip().lstrip("*").strip().startswith("@"):
            break
        out.append(l)
    text = "\n".join(out).rstrip()
    return text if text.endswith("*/") else text + "\n */"


def screen_task(root, n, edges_out):
    lines = read_lines(root, n["file"])
    parts = [f"Класс: `{n['cls']}` ({n['file']}:{n['line']})"]
    kd = kdoc_above(lines, n["line"])
    parts.append("Комментарий к экрану:\n```\n" + (kd or "(нет)") + "\n```")
    for vm in n.get("vms", [])[:1]:
        vk = kdoc_above(read_lines(root, vm["file"]), vm["line"])
        parts.append(f"ViewModel: `{vm['cls']}`\n```\n" + (vk or "(нет комментария)") + "\n```")
    if not kd:
        parts.append(f"Объявление экрана:\n```{fence(n['file'])}\n" + snippet(lines, n["line"], 0, 6) + "\n```")
    evs = [e["name"] for e in n.get("events", [])][:15]
    if evs:
        parts.append("События аналитики на экране: " + "; ".join(evs))
    if edges_out:
        parts.append("Куда ведёт: " + ", ".join(sorted(set(edges_out)))[:300])
    return "\n\n".join(parts)


def edge_task(root, e, nodes):
    f, _, line = e["sites"][0].rpartition(":")
    lines = read_lines(root, f)
    src = nodes.get(e["from"], {}).get("cls", e["from"])
    dst = nodes.get(e["to"], {}).get("cls", e["to"])
    head = f"Переход: `{src}` → `{dst}` (тип {e['type']}{', через ' + e['via'] if e.get('via') else ''})"
    return head + f"\n\nКод ({f}):\n```{fence(f)}\n" + snippet(lines, int(line), 14, 4) + "\n```"


def unresolved_task(root, u, nodes):
    lines = read_lines(root, u["file"])
    dst = nodes.get(u["target"], {}).get("cls", u["target"])
    cands = ", ".join(f"`{c}`" for c in u.get("candidates", [])) or "(нет)"
    return (f"Ведёт на экран `{dst}`. Код находится в `{u['context']}`, неясно, с какого экрана.\n\n"
            f"Код ({u['file']}):\n```{fence(u['file'])}\n" + snippet(lines, u["line"], 16, 4) + "\n```\n\n"
            f"Варианты экрана-источника (`from`): {cands}")


def any_filled(work):
    for name in os.listdir(work):
        if not name.endswith(".answers.json"):
            continue
        try:
            with open(os.path.join(work, name), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        for v in data.values():
            if isinstance(v, dict) and any(isinstance(x, str) and x.strip() for x in v.values()):
                return True
    return False


def main():
    ap = argparse.ArgumentParser(description="Подготовка заданий для модели")
    ap.add_argument("dir", help="каталог карты, например build/app-map/tasks")
    ap.add_argument("--root", default=".", help="корень репозитория")
    ap.add_argument("--no-edges", action="store_true", help="не просить подписи переходов")
    ap.add_argument("--force", action="store_true", help="пересоздать пакеты, даже если ответы уже заполнены")
    ap.add_argument("--fresh", action="store_true", help="не брать ответы прошлых сборок из кеша")
    args = ap.parse_args()
    util.setup_console()

    root = os.path.abspath(args.root)
    facts_path = os.path.join(args.dir, "facts.json")
    if not os.path.isfile(facts_path):
        print(f"ОШИБКА: нет {facts_path}. Сначала запусти scan.py")
        return 2
    with open(facts_path, encoding="utf-8") as fh:
        facts = json.load(fh)
    nodes = {n["id"]: n for n in facts["nodes"]}

    out_edges = {}
    for e in facts["edges"]:
        out_edges.setdefault(e["from"], []).append(nodes.get(e["to"], {}).get("cls", e["to"]))

    items = []
    owners = navmodel.part_candidates(facts)
    for n in facts["nodes"]:
        if n.get("inScope") and n["kind"] in ("screen", "dialog"):
            text = screen_task(root, n, out_edges.get(n["id"], []))
            tmpl = {"title": "", "desc": ""}
            if owners.get(n["id"]):
                text += ("\n\nВозможный экран-владелец (`partOf`): " + ", ".join(f"`{o}`" for o in owners[n["id"]])
                         + ". Если это не отдельный экран, а состояние или часть одного из них (фильтр, шторка, вкладка, режим "
                           "того же экрана), укажи его id. Если это самостоятельный экран, оставь пустым.")
                tmpl["partOf"] = ""
            items.append((f"screen:{n['id']}", "screen", text, tmpl, history.stable_key("screen", n)))
    if not args.no_edges:
        for e in facts["edges"]:
            src = nodes.get(e["from"], {})
            if src.get("kind") in ("screen", "dialog") and e["type"] not in ("back", "tab", "provide"):
                items.append((f"edge:{e['id']}", "edge", edge_task(root, e, nodes), {"label": ""}, history.stable_key("edge", e)))
    for u in facts.get("unresolved", []):
        if not u.get("candidates"):
            continue
        items.append((f"unresolved:{u['id']}", "unresolved", unresolved_task(root, u, nodes), {"from": "", "label": ""},
                      history.stable_key("unresolved", u)))

    work = os.path.join(args.dir, "work")
    os.makedirs(work, exist_ok=True)
    store = history.load_store(args.dir)
    if history.harvest(work, store):
        history.save_store(args.dir, store)
    facts_id = facts["meta"].get("factsHash") or facts["meta"].get("generatedAt")
    prev_items = history.read_json(os.path.join(work, "_items.json"), {}) or {}
    if not args.force and prev_items.get("facts") == facts_id and any_filled(work):
        print("В work/ уже есть заполненные ответы для этих фактов. Пакеты не пересозданы, чтобы ответы не потерялись.")
        print("Продолжай заполнять текущие пакеты или запусти build.py. Пересоздать с нуля: добавь --force.")
        return 0
    for name in os.listdir(work):
        if name.startswith("batch_") or name in ("reused.answers.json", "_items.json"):
            os.remove(os.path.join(work, name))

    meta_items, reused, todo, hinted = {}, {}, [], 0
    for key, kind, text, tmpl, stable in items:
        fp = history.task_fp(text)
        meta_items[key] = {"stable": stable, "fp": fp}
        exact, last = (None, None) if args.fresh else history.lookup(store, stable, fp)
        if exact and history.filled(exact) and set(exact) == set(tmpl):
            reused[key] = exact
            continue
        if last and history.filled(last) and set(last) == set(tmpl):
            tmpl = dict(last)
            text = ("Ответ ниже заполнен по прошлой версии кода. Проверь его и исправь, если код теперь говорит другое.\n\n"
                    + text)
            hinted += 1
        todo.append((key, kind, text, tmpl))
    items = todo
    history.write_json(os.path.join(work, "_items.json"), {"facts": facts_id, "items": meta_items})
    if reused:
        history.write_json(os.path.join(work, "reused.answers.json"), reused, indent=2)

    rules = {
        "screen": f"Заполни `title` — название экрана по-русски, как его назвал бы пользователь, до {TITLE_MAX} символов "
                  f"(например «Создание задания»). Заполни `desc` — одно предложение до {DESC_MAX} символов: что пользователь делает на экране. "
                  "Если есть поле `partOf`, заполни его только когда уверен, что это часть другого экрана, а не отдельный экран.",
        "edge": f"Заполни `label` — что делает пользователь или какое условие ведёт к переходу, до {LABEL_MAX} символов, "
                f"по-русски, со строчной буквы (например «тап по заданию», «после сохранения»).",
        "unresolved": "Заполни `from` — id экрана-источника строго из списка вариантов, и `label` как для перехода. "
                      "Если по коду нельзя понять источник, оставь `from` пустым.",
    }
    batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]
    for bi, batch in enumerate(batches, 1):
        md = [f"# Пакет {bi} из {len(batches)}", "",
              f"Заполни файл `batch_{bi:02d}.answers.json` в этой же папке. Меняй только значения-строки, ключи не трогай.",
              "Пиши по-русски. Если ответа нет в показанном коде, оставь пустую строку. Ничего не придумывай.", ""]
        kinds = sorted({k for _, k, _, _ in batch})
        md.append("Правила:")
        for k in kinds:
            md.append(f"- {k}: {rules[k]}")
        md.append("")
        answers = {}
        for key, kind, text, tmpl in batch:
            md.append(f"## `{key}`")
            md.append("")
            md.append(text)
            md.append("")
            answers[key] = tmpl
        with open(os.path.join(work, f"batch_{bi:02d}.md"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(md))
        with open(os.path.join(work, f"batch_{bi:02d}.answers.json"), "w", encoding="utf-8") as fh:
            rows = [f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}" for k, v in answers.items()]
            fh.write("{\n" + ",\n".join(rows) + "\n}\n")

    counts = {k: sum(1 for _, kk, _, _ in items if kk == k) for k in ("screen", "edge", "unresolved")}
    if reused or hinted:
        print(f"Ответы прошлых сборок: взято без изменений {len(reused)}, на проверку (код изменился) {hinted}")
    print(f"Заданий: экраны {counts['screen']}, переходы {counts['edge']}, без источника {counts['unresolved']}")
    if not batches:
        print("Новых заданий нет: шаг 5 не нужен, переходи к сборке карты (шаг 6).")
        return 0
    print(f"Пакетов: {len(batches)} (по {BATCH_SIZE} заданий)")
    for bi in range(1, len(batches) + 1):
        print(f"  {os.path.join(args.dir, 'work', f'batch_{bi:02d}.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
