#!/usr/bin/env python3
"""Шаг 6 скилла app-map: проверка ответов модели, сборка app-map.json и app-map.html.

Запуск из корня репозитория:
    python3 .gigacode/skills/app-map/scripts/build.py build/app-map/tasks

Работает и без ответов модели: тогда названия экранов берутся из имён классов.
"""

import copy
import argparse
import glob
import json
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import util  # noqa: E402
import history  # noqa: E402
import navmodel  # noqa: E402
import startup  # noqa: E402
import request_review  # noqa: E402
import screenshots  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "templates", "map.html")
TITLE_MAX = 40
DESC_MAX = 160
LABEL_MAX = 30
MAX_ROWS = 8


SUFFIXES = r"(ViewController|Controller|Screen|Fragment|Activity|Dialog|BottomSheet|Sheet|View|Page|Route|Content|Fp)$"


def humanize(cls):
    raw = cls.split(".")[-1] if "/" not in cls and ":" not in cls else cls
    name = re.sub(SUFFIXES, "", raw) or raw
    name = re.sub(SUFFIXES, "", name) or name
    name = re.sub(r"[_/\-]+", " ", name).strip() or raw
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return name[:1].upper() + name[1:]


def load_answers(work):
    merged, problems = {}, []
    for path in sorted(glob.glob(os.path.join(work, "*.answers.json"))):
        name = os.path.basename(path)
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as ex:
            problems.append(f"{name}: файл не читается как JSON ({ex}). Ответы пакета пропущены")
            continue
        if not isinstance(data, dict):
            problems.append(f"{name}: ожидался объект JSON. Ответы пакета пропущены")
            continue
        for k, v in data.items():
            if isinstance(v, dict) and (k not in merged or any(isinstance(x, str) and x.strip() for x in v.values())):
                merged[k] = (v, name)
    return merged, problems


def clean(v, limit):
    if not isinstance(v, str):
        return ""
    v = " ".join(v.split()).strip().strip(".")
    return v[:limit]


def apply_answers(facts, answers, problems, part_of=None):
    nodes = {n["id"]: n for n in facts["nodes"]}
    edges = {e["id"]: e for e in facts["edges"]}
    unresolved = {u["id"]: u for u in facts.get("unresolved", [])}
    used = {"screen": 0, "edge": 0, "unresolved": 0}
    for key, (val, src) in answers.items():
        kind, _, ident = key.partition(":")
        if kind == "screen" and ident in nodes:
            t, d = clean(val.get("title"), TITLE_MAX), clean(val.get("desc"), DESC_MAX)
            if t:
                nodes[ident]["title"] = t
                nodes[ident]["titleBy"] = "llm"
            if d:
                nodes[ident]["desc"] = d
            po = clean(val.get("partOf"), 200).strip("`")
            if po and part_of is not None:
                part_of[ident] = po
            used["screen"] += bool(t or d or po)
        elif kind == "edge" and ident in edges:
            lab = clean(val.get("label"), LABEL_MAX)
            if lab:
                edges[ident]["label"] = lab[0].lower() + lab[1:]
                edges[ident]["labelBy"] = "llm"
                used["edge"] += 1
        elif kind == "unresolved" and ident in unresolved:
            u = unresolved[ident]
            frm = clean(val.get("from"), 200).strip("`")
            if not frm:
                continue
            if frm not in u.get("candidates", []) or frm not in nodes:
                problems.append(f"{src}: {key}: «{frm}» нет в списке вариантов, ответ отброшен")
                continue
            facts["edges"].append({
                "id": f"L{ident}", "from": frm, "to": u["target"], "type": u["type"], "via": u.get("via"),
                "file": u["file"], "line": u["line"], "sites": [f"{u['file']}:{u['line']}"], "cond": u.get("cond"),
                "provenance": "llm", "label": clean(val.get("label"), LABEL_MAX) or None,
            })
            u["resolved"] = True
            used["unresolved"] += 1
        else:
            problems.append(f"{src}: неизвестный ключ {key}, пропущен")
    return used


def insights(facts):
    nodes = {n["id"]: n for n in facts["nodes"]}
    scr = [n for n in facts["nodes"] if n.get("inScope") and n["kind"] in ("screen", "dialog")]
    by_event = {}
    for n in scr:
        for e in n["events"]:
            by_event.setdefault(e["name"], []).append(n["id"])
    incoming = {}
    for e in facts["edges"]:
        if e["type"] != "back":
            incoming.setdefault(e["to"], []).append(e)
    for n in scr:
        ins = []
        dup = {}
        for e in n["events"]:
            others = [o for o in by_event[e["name"]] if o != n["id"]]
            for o in others:
                dup.setdefault(o, []).append(e["name"])
        for o, evs in sorted(dup.items(), key=lambda x: -len(x[1])):
            if len(evs) >= 2:
                title = nodes[o].get("title") or o
                evs = sorted(set(evs))
                ins.append({"level": "warn",
                            "text": f"Общие события с экраном «{title}»: {len(evs)}. В аналитике эти два экрана не различить, "
                                    f"если в событиях нет параметра, указывающего экран",
                            "go": o, "events": evs})
        if n.get("parent") == navmodel.NO_ENTRY:
            why = ("на экран ведут только экраны, у которых тоже не найден вход" if incoming.get(n["id"]) else
                   "в коде не найдено, откуда открывается экран: скорее всего, из другой фичи или через нестандартную "
                   "навигацию (хост, роутер, список экранов)")
            ins.append({"level": "info", "text": "Вход не найден: " + why})
        if not n["events"]:
            ins.append({"level": "info", "text": "События аналитики не найдены. Возможно, они отправляются через общий фасад или их нет"})
        n["insights"] = ins
    return by_event


def screens_view(m, current=None):
    """Для сравнения сборок — только экраны и переходы между ними, без корней навигации.
    Если в текущей карте экран стал частью другого (parts), в старой карте он тоже сливается с владельцем,
    чтобы свёртка не выглядела как удаление экрана."""
    alias = {}
    for n in (current or {}).get("nodes") or []:
        for p in n.get("parts") or []:
            alias[p["id"]] = n["id"]
    nodes = [n for n in m.get("nodes") or [] if n.get("kind") in navmodel.SCREEN]
    if alias and current is not None:
        by_id = {n["id"]: dict(n) for n in nodes}
        for old, owner in alias.items():
            if old in by_id and owner in by_id:
                o, c = by_id[owner], by_id.pop(old)
                for k, key in (("events", "name"), ("endpoints", "endpoint"), ("vms", "cls")):
                    have = {x[key] for x in o.get(k) or []}
                    o[k] = list(o.get(k) or []) + [x for x in c.get(k) or [] if x[key] not in have]
                o["toggles"] = sorted(set(o.get("toggles") or []) | set(c.get("toggles") or []))
        nodes = list(by_id.values())
    ids = {n["id"] for n in nodes}
    edges, seen = [], set()
    for e in m.get("edges") or []:
        e2 = e if current is None else dict(e, **{"from": alias.get(e["from"], e["from"]), "to": alias.get(e["to"], e["to"])})
        if e2["from"] in ids and e2["to"] in ids and e2["from"] != e2["to"] and e2["type"] != "unknown":
            k = (e2["from"], e2["to"], e2["type"])
            if k not in seen:
                seen.add(k)
                edges.append(e2)
    return {"meta": m.get("meta") or {}, "nodes": nodes, "edges": edges}


EVIDENCE_TEXT = {"direct": "в коде экрана или его ViewModel", "chain": "по цепочке вызовов",
                 "declared": "в навигационном графе, маршрутах или манифесте", "di": "догадка по внедрению зависимостей",
                 "llm": "источник указала модель", "unknown": "без отметки (факты старой версии scan.py)"}


def quality(facts):
    """Проверка графа после сборки (идея graph-reviewer из Understand Anything: детерминированные проверки, отчёт
    о том, что подтверждено, а что нет). Каждый переход между экранами получает evidence — чем он подтверждён."""
    nodes = {n["id"]: n for n in facts["nodes"]}
    scr = {nid for nid, n in nodes.items() if n["kind"] in navmodel.SCREEN}
    by = {}
    dangling = 0
    for e in facts["edges"]:
        if e["from"] not in nodes or e["to"] not in nodes:
            dangling += 1
            continue
        if e.get("provenance") == "llm":
            e["evidence"] = "llm"
        if not e.get("evidence"):
            e["evidence"] = "unknown"  # факты собраны старой версией scan.py
        if e["from"] in scr and e["to"] in scr and e["type"] not in navmodel.NAV_SKIP and not e.get("startupAdded"):
            by[e["evidence"]] = by.get(e["evidence"], 0) + 1
    total = sum(by.values())
    guessed = by.get("di", 0)
    q = {"edges": total, "byEvidence": by, "confirmed": total - guessed - by.get("unknown", 0), "guessed": guessed, "dangling": dangling,
         "noEntry": facts["meta"].get("noEntry", 0),
         "unresolved": sum(1 for u in facts.get("unresolved", []) if not u.get("resolved")),
         "screensWithoutEvents": sum(1 for nid in scr if nodes[nid].get("inScope") and not nodes[nid].get("events"))}
    facts["meta"]["quality"] = q
    return q


def public_view(facts):
    """HTML contains only source-supported paths; diagnostic data stays outside."""
    result = copy.deepcopy(facts)
    allowed = {"direct", "chain", "declared"}
    result["edges"] = [e for e in result["edges"] if e.get("evidence") in allowed and e.get("type") != "unknown"]
    # Recalculate reachability: a confirmed subgraph is not a confirmed route from launch.
    roots = [r for r in result["meta"].get("roots", []) if r["kind"] != "unknown"]
    seen = {r["id"] for r in roots}
    while True:
        nxt = seen | {e["to"] for e in result["edges"] if e["from"] in seen and e["type"] != "back"}
        if nxt == seen:
            break
        seen = nxt
    result["nodes"] = [n for n in result["nodes"] if n["id"] in seen]
    result["edges"] = [e for e in result["edges"] if e["from"] in seen and e["to"] in seen]
    for e in result["edges"]:
        if "backTo" in e:
            e["backTo"] = [x for x in e["backTo"] if x in seen or x in ("exit", "other")]
    for n in result["nodes"]:
        n.pop("endpointCandidates", None)
        n.pop("deeplinkCandidates", None)
        n["deeplinks"] = [d for d in n.get("deeplinks", []) if startup.is_full_uri(d.get("uri"))]
        n.pop("requestReview", None)
        n["requestData"] = [x for x in n.get("requestData", []) if x["status"] in ("cached", "earlier")]
        n["insights"] = [i for i in n.get("insights", []) if not i.get("text", "").startswith("Вход не найден") and (not i.get("go") or i["go"] in seen)]
        n["back"] = [x for x in n.get("back", []) if x in seen or x in ("exit", "other")]
    m = result["meta"]
    m["roots"] = roots
    m.pop("requestReview", None)
    m.pop("quality", None)
    m.pop("noEntry", None)
    m.pop("diff", None)
    result.pop("unresolved", None)
    result.pop("returns", None)
    if m.get("startup"):
        m["startup"].pop("limitations", None)
        m["startup"].pop("deeplinkCoverage", None)
        m["startup"]["ways"] = [w for w in m["startup"]["ways"] if "не определён" not in w["first"]]
    st = m["stats"]
    st["screens"] = sum(n.get("inScope") and n["kind"] in navmodel.SCREEN for n in result["nodes"])
    st["edges"] = sum(e["type"] != "back" and not e.get("startupAdded") for e in result["edges"])
    st["deeplinks"] = sum(len(n.get("deeplinks", [])) for n in result["nodes"])
    st["events"] = len({e["name"] for n in result["nodes"] if n.get("inScope") for e in n["events"]})
    st["roots"] = {k: sum(r["kind"] == k for r in roots) for k in ("app","feature","deeplink")}
    st.pop("noEntry", None)
    st.pop("unresolvedLeft", None)
    return result


def main():
    ap = argparse.ArgumentParser(description="Сборка карты приложения")
    ap.add_argument("dir", help="каталог карты, например build/app-map/tasks")
    ap.add_argument("--base", default=None, help="с какой сборкой сравнивать: файл app-map.json или снимок из history/")
    ap.add_argument("--screenshots", action="store_true", help="режим скриншотов из подтверждённого сеанса захвата")
    args = ap.parse_args()
    util.setup_console()

    facts_path = os.path.join(args.dir, "facts.json")
    if not os.path.isfile(facts_path):
        print(f"ОШИБКА: нет {facts_path}. Сначала запусти scan.py")
        return 2
    with open(facts_path, encoding="utf-8") as fh:
        facts = json.load(fh)

    work = os.path.join(args.dir, "work")
    answers, problems = load_answers(work)
    part_of = {}
    used = apply_answers(facts, answers, problems, part_of)
    store = history.load_store(args.dir)
    if history.harvest(work, store):
        history.save_store(args.dir, store)
    for n in facts["nodes"]:
        if not n.get("title"):
            if n["kind"] == "entry":
                n["title"] = f"{n.get('api', '')}.{n.get('member', '')}"
            elif n["kind"] == "deeplink":
                n["title"] = "Deeplink " + n["cls"].split(".")[-1]
            else:
                n["title"] = humanize(n["cls"])
            n["titleBy"] = "auto"
        for k in ("events", "endpoints", "toggles", "vms"):
            n.setdefault(k, [])
        seen, eps = set(), []
        for e in n["endpoints"]:
            if e["endpoint"] not in seen:
                seen.add(e["endpoint"])
                eps.append(e)
        n["endpoints"] = eps
    folded = navmodel.fold_parts(facts, part_of, problems)
    navmodel.attach_entries(facts)
    try:
        startup_info = startup.integrate(facts, args.dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ОШИБКА: стартовые маршруты: {exc}")
        return 2
    try:
        requests = request_review.apply(facts, args.dir)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ОШИБКА: проверка запросов: {exc}")
        return 2
    roots = navmodel.build_tree(facts)
    navmodel.stack_model(facts)
    quality(facts)
    by_event = insights(facts)
    ncols = navmodel.tree_layout(facts)
    scr_ids = {n["id"] for n in facts["nodes"] if n["kind"] in navmodel.SCREEN}
    facts["meta"]["stats"] = {
        "screens": sum(1 for n in facts["nodes"] if n.get("inScope") and n["kind"] in ("screen", "dialog")),
        "edges": sum(1 for e in facts["edges"] if e["from"] in scr_ids and e["to"] in scr_ids and e["type"] != "back" and not e.get("startupAdded")),
        "events": len(by_event), "roots": {k: sum(1 for r in roots if r["kind"] == k) for k in ("app", "feature", "deeplink", "unknown") if any(r["kind"] == k for r in roots)}, "noEntry": facts["meta"].get("noEntry", 0), "folded": folded,
        "deeplinks": sum(len(n.get("deeplinks") or []) for n in facts["nodes"]),
        "toggles": len({t for n in facts["nodes"] if not n.get("startupContext") for t in n["toggles"]}),
        "unresolvedLeft": sum(1 for u in facts.get("unresolved", []) if not u.get("resolved")),
        "llm": used,
    }

    suffix = ""
    out_json = os.path.join(args.dir, f"app-map{suffix}.json")
    facts["meta"]["schemaVersion"] = util.SCHEMA_VERSION
    facts["meta"]["diffBase"] = None
    facts["meta"]["diff"] = None
    prev = history.read_json(out_json)
    same_scan = bool(prev and facts["meta"].get("factsHash")
                     and (prev.get("meta") or {}).get("factsHash") == facts["meta"]["factsHash"])
    base_name = None
    if prev and not same_scan:
        base_name = "history/" + history.snapshot(args.dir, out_json, prev.get("meta") or {})
    elif same_scan:
        base_name = (prev.get("meta") or {}).get("diffBase")
    if args.base:
        path = args.base if os.path.isfile(args.base) else os.path.join(args.dir, "history", args.base)
        if not os.path.isfile(path):
            print(f"ОШИБКА: не найден {args.base}. Снимки прошлых сборок лежат в {os.path.join(args.dir, 'history')}")
            return 2
        base_name = util.relpath(path, args.dir)
    base = history.read_json(os.path.join(args.dir, base_name)) if base_name else None
    facts["meta"]["diffBase"] = base_name if base else None
    if base:
        facts["meta"]["diff"] = history.diff_maps(screens_view(base, facts), screens_view(facts))
    public = public_view(facts)
    images, shot_meta, shot_missing = {}, {}, {}
    if args.screenshots:
        try:
            images, shot_meta, shot_missing = screenshots.apply(args.dir, public)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"ОШИБКА: скриншоты: {exc}")
            return 2
        summary = {"enabled": True, "captured": len(images), "total": len(screenshots.targets(public))}
        facts["meta"]["screenshots"] = summary
        public["meta"]["screenshots"] = summary
        for n in facts["nodes"]:
            if n["id"] in shot_meta:
                n["screenshot"] = shot_meta[n["id"]]
        print(f"Скриншоты: {summary['captured']} из {summary['total']} экранов подтверждены")
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump(facts, fh, ensure_ascii=False, indent=1)
    with open(TEMPLATE, encoding="utf-8") as fh:
        tpl = fh.read()
    data = json.dumps(public, ensure_ascii=False).replace("</", "<\\/")
    html = tpl.replace("/*__APP_MAP_SCREENSHOTS__*/null", json.dumps(images), 1).replace("/*__APP_MAP_DATA__*/null", data, 1)
    out_html = os.path.join(args.dir, f"app-map{suffix}.html")
    with open(out_html, "w", encoding="utf-8") as fh:
        fh.write(html)

    report = {"navigation": {"quality": facts["meta"]["quality"], "unresolved": facts.get("unresolved", []),
                 "excludedEdges": [e for e in facts["edges"] if e.get("evidence") not in ("direct","chain","declared")],
                 "excludedScreens": [n["id"] for n in facts["nodes"] if n.get("branch") == navmodel.NO_ENTRY]},
              "requests": {n["id"]: {"candidates": n.get("endpointCandidates", []), "excluded": [x for x in n.get("requestData", []) if x["status"] == "excluded"]} for n in facts["nodes"] if n.get("inScope")},
              "deeplinks": {"coverage": (facts["meta"].get("startup") or {}).get("deeplinkCoverage"),
                            "candidates": {n["id"]: n.get("deeplinkCandidates", []) for n in facts["nodes"] if n.get("deeplinkCandidates")}},
              "startupLimitations": (facts["meta"].get("startup") or {}).get("limitations", [])}
    if args.screenshots:
        report["screenshots"] = {"missing": shot_missing, "summary": facts["meta"]["screenshots"]}
    with open(os.path.join(args.dir, "validation-diagnostics.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    st = facts["meta"]["stats"]
    print(f"Запросы: проверено экранов {requests['reviewedScreens']}, сетевых цепочек {requests['network']}, чтений кеша {requests['cached']}, предзагрузок {requests['earlier']}, исключено {requests['excluded']}, непроверенных кандидатов {requests['candidates']}")
    if startup_info:
        print(f"Стартовые маршруты: корней {len(startup_info['roots'])}, контекстных экранов {startup_info['contextScreens']}, переходов {startup_info['pathEdges']}")
    coverage = (startup_info or {}).get("deeplinkCoverage")
    if coverage is None:
        print("Диплинки: реестр механизмов отсутствует; полнота не проверена (старый формат startup.json)")
    else:
        mechanisms = coverage["mechanisms"]
        print(f"Диплинки: механизмов {len(mechanisms)}, проверено {sum(m['status'] == 'reviewed' for m in mechanisms)}, частично {sum(m['status'] == 'partial' for m in mechanisms)}, исключено {sum(m['status'] == 'excluded' for m in mechanisms)}; ограничения — validation-diagnostics.json")
    print(f"Ответы модели приняты: названия экранов {used['screen']}, подписи переходов {used['edge']}, "
          f"источники {used['unresolved']}")
    if problems:
        print(f"Проблемы в ответах ({len(problems)}):")
        for p in problems[:30]:
            print("  - " + p)
    print(f"Экранов {st['screens']}, переходов {st['edges']}, уникальных событий {st['events']}, тогглов {st['toggles']}, "
          f"колонок раскладки {ncols}, без источника осталось {st['unresolvedLeft']}")
    q = facts["meta"]["quality"]
    parts = [f"{EVIDENCE_TEXT[k]} {v}" for k, v in sorted(q["byEvidence"].items(), key=lambda x: -x[1]) if k != "di"]
    print(f"Качество графа: подтверждено {q['confirmed']} из {q['edges']} переходов ({', '.join(parts) or 'нет'})"
          + (f"; догадок {q['guessed']} — исключены из HTML, см. validation-diagnostics.json" if q["guessed"] else "")
          + (f"; мест перехода без источника {q['unresolved']}" if q["unresolved"] else ""))
    kinds = {}
    for r in roots:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    print(f"Корни: старт приложения {kinds.get('app', 0)}, входы из других фич {kinds.get('feature', 0)}, "
          f"только по диплинку {kinds.get('deeplink', 0)}; вход не найден у экранов: {st['noEntry']}; "
          f"диплинков: {st['deeplinks']}; частей экранов свёрнуто: {folded}")
    if st["noEntry"]:
        lost = [n.get("title") or n["id"] for n in facts["nodes"] if n.get("parent") == navmodel.NO_ENTRY]
        print("  Вход не найден (начала цепочек): " + ", ".join(lost[:10]) + (f" и ещё {len(lost) - 10}" if len(lost) > 10 else ""))
    diff = facts["meta"]["diff"]
    if diff:
        b = diff["base"]
        where = ", ".join(x for x in (b.get("commit") and "коммит " + b["commit"], b.get("branch") and "ветка " + b["branch"],
                                      (b.get("generatedAt") or "")[:16].replace("T", " ")) if x)
        screen_ids = {n["id"] for n in facts["nodes"] if n.get("inScope") and n["kind"] in ("screen", "dialog")}
        print(f"Изменения с прошлой сборки ({where}): {history.diff_summary(diff, screen_ids)}")
    else:
        print("Прошлой сборки этой карты нет: сравнивать не с чем")
    print(f"Готово: {out_html}")
    print(f"Также: {out_json} (данные)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
