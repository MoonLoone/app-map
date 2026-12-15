#!/usr/bin/env python3
"""Подбор профиля app-map под мобильный проект (шаги 1–2 скилла).

    python3 .gigacode/skills/app-map/scripts/profile_tool.py features
        Список фич (путей для --scope) с числом классов с «экранными» именами. Профиль не нужен.

    python3 .gigacode/skills/app-map/scripts/profile_tool.py detect --scope <путь|all>
        Определяет платформу (Android или iOS), пробует пресеты на коде scope и считает покрытие:
        какую долю классов с «экранными» именами пресет распознал. Если ни один пресет не покрывает
        код, включает режим исследования: сам находит базовые классы экранов и вызовы навигации
        и отмечает их в анкете. Пишет:
          build/app-map/_profile/detect.md            — отчёт с примерами из кода (читать)
          build/app-map/_profile/profile.answers.json — анкета (проверить и при необходимости поправить)

    python3 .gigacode/skills/app-map/scripts/profile_tool.py apply
        Собирает профиль из анкеты, проверяет его пробным прогоном и пишет build/app-map/profile.json.

    python3 .gigacode/skills/app-map/scripts/profile_tool.py show
        Показывает, какой профиль сейчас используется.

Регулярные выражения пишет скрипт. В анкете только выбор из готовых значений.
"""

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profiles  # noqa: E402
import util  # noqa: E402
from lang import Index, LANG_EXT, DEFAULT_SKIP_DIRS  # noqa: E402
from scan import Scanner, DECL_BEFORE, FACTORY, DATAISH, screenish_classes, scope_prefixes, in_scope  # noqa: E402

WORK = os.path.join("build", "app-map", "_profile")
SCREENISH = re.compile(r"(Screen|Fragment|Activity|ViewController|Controller|Page|Dialog|BottomSheet|Sheet|Scene)$")
TRIVIAL = {"Any", "Object", "NSObject", "Parcelable", "Serializable", "Equatable", "Hashable", "Identifiable",
           "Codable", "Decodable", "Encodable", "Sendable", "ObservableObject", "CustomStringConvertible",
           "LifecycleObserver", "DefaultLifecycleObserver", "CoroutineScope", "Comparable", "Cloneable"}
NOISE = {"if", "else", "when", "return", "val", "var", "let", "guard", "try", "await", "it", "this", "self", "super",
         "apply", "also", "run", "with", "takeIf", "listOf", "setOf", "mapOf", "arrayOf", "remember", "Modifier",
         "launch", "async", "map", "flatMap", "filter", "forEach", "lazy", "require", "check", "println", "print",
         "Text", "Button", "Box", "Column", "Row", "VStack", "HStack", "ZStack", "Image", "String", "Int", "Bundle",
         "Unit", "emptyList", "Result", "Some", "None", "Optional", "assert", "fatalError", "DispatchQueue", "Task",
         "copy", "update", "get", "set", "List", "listOfNotNull", "mutableListOf", "buildList", "Pair", "to", "value",
         "first", "last", "getOrNull", "orEmpty", "emit", "trySend", "tryEmit", "warn", "info", "debug", "error", "verbose", "trace", "collect", "lifecycle", "invoke", "Array",
         "Dictionary", "Set", "append", "insert", "init", "some", "body", "padding", "frame", "onAppear", "onTapGesture"}
NAV_WORD = [(re.compile(r"(?i)backto|popto|popuntil|backuntil|popbackstack|navigateup|dismissto"), "back"),
            (re.compile(r"(?i)clear|root|reset|newtask|replaceall"), "clear"), (re.compile(r"(?i)replace"), "replace"),
            (re.compile(r"(?i)dialog|sheet|present|modal|popup|alert|bottomsheet"), "dialog"),
            (re.compile(r"(?i)tab"), "tab"),
            (re.compile(r"(?i)forward|push|open|navigate|show|start|goto|^go$|commit"), "forward")]
SCREEN_BASE_NAME = re.compile(r"(Screen|Page|Fragment|Activity|ViewController|Controller)$")
ARG_TOKEN = r'''\s*(?:\w+\s*[=:]\s*)?(?:"[^"\n]{3,}"|[A-Z][A-Z0-9_]{2,}\b|[A-Z]\w*\.[A-Za-z]\w*|\.[a-z]\w*)'''
ANALYTIC_RECV = re.compile(r"\b(\w*(?:[Aa]nalytic|[Tt]racker|[Mm]etric|[Ll]ogger|[Rr]eporter|[Ee]vents?)\w*)\s*[?!]?\s*\.\s*(\w+)\s*\(" + ARG_TOKEN)
TOGGLE_RECV = re.compile(r"\b(\w*(?:[Tt]oggle|[Ff]lag|[Rr]emote[Cc]onfig|[Ee]xperiment|[Ff]eature[Ss]?[Cc]onfig|[Ff]eatures)\w*)\s*[?!]?\s*\.\s*(\w+)\s*\(" + ARG_TOKEN)
BOOLISH = re.compile(r"(?i)^(is|has|get|bool|enabled|check|variant|value|feature|flag)")
LABEL = r"(?:(?:name|event|eventName|tag|metric)\s*[=:]\s*)?"
TOKEN = r"(\"(?:[^\"\\]|\\.)+\"|[A-Z][A-Z0-9_]{2,}|[A-Z]\w*\.[A-Za-z]\w*(?:\.[A-Za-z]\w*)?|\.[a-z]\w*)"
NAV_CHOICES = ("forward", "replace", "clear", "clear_to_root", "back", "dialog", "tab", "provide", "none", "")
BASE_CHOICES = ("screen", "dialog", "exclude", "")
NAV_OWNER = re.compile(r"^(Router|Navigator|Coordinator|Flow|Launcher|Navigation)$")
ENDPOINT_KEY = re.compile(r"\b(\w*(?:[Ee]ndpoint|[Pp]ath|[Uu]rl|URL|[Oo]peration))\s*[=:]\s*(\"(?:[^\"\\\n]|\\.)*\"|[A-Z][A-Z0-9_]{2,}\b)")
DIALOG_BASE = re.compile(r"(Dialog|Sheet|BottomSheet|Popup|Alert)$")
MODAL_RECV = re.compile(r"(?i)sheet|dialog|modal|popup")
DEBUG_BASE = re.compile(r"(?i)debug|test|sample|demo|mock|preview")
NOT_MOBILE = ("ОШИБКА: это не похоже на мобильное приложение: нет Android-модулей (AndroidManifest.xml, плагин com.android)\n"
              "и нет iOS-кода (Swift с import UIKit или SwiftUI).\n"
              "Скилл app-map работает только с мобильными приложениями. Запусти из корня репозитория приложения.")


def count_sources(root):
    counts = {"kotlin": 0, "java": 0, "swift": 0}
    markers = {"android": [], "ios": []}
    mobile = {"android": False, "ios": False}
    swift_checked = 0
    for d, dirs, files in os.walk(root):
        rel_dir = os.path.relpath(d, root).replace(os.sep, "/")
        depth = 0 if rel_dir == "." else rel_dir.count("/") + 1
        for x in list(dirs):
            if x.endswith((".xcodeproj", ".xcworkspace")) and depth <= 2:
                markers["ios"].append(os.path.join(rel_dir, x))
        dirs[:] = [x for x in dirs if x not in DEFAULT_SKIP_DIRS and not x.startswith(".") and not x.endswith((".xcodeproj", ".xcworkspace"))]
        for fn in files:
            if fn == "AndroidManifest.xml":
                mobile["android"] = True
            if fn in ("build.gradle", "build.gradle.kts") and not mobile["android"]:
                try:
                    with open(os.path.join(d, fn), encoding="utf-8", errors="ignore") as fh:
                        if "com.android" in fh.read():
                            mobile["android"] = True
                except OSError:
                    pass
            if fn.endswith(".swift") and not mobile["ios"] and swift_checked < 400:
                swift_checked += 1
                try:
                    with open(os.path.join(d, fn), encoding="utf-8", errors="ignore") as fh:
                        if re.search(r"^\s*import\s+(UIKit|SwiftUI)\b", fh.read(), re.M):
                            mobile["ios"] = True
                except OSError:
                    pass
            if depth <= 2 and fn in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "AndroidManifest.xml"):
                markers["android"].append(os.path.join(rel_dir, fn))
            if depth <= 2 and fn in ("Package.swift", "Podfile"):
                markers["ios"].append(os.path.join(rel_dir, fn))
            for lang, exts in LANG_EXT.items():
                if fn.endswith(exts):
                    counts[lang] += 1
    if not mobile["android"]:
        counts["kotlin"] = counts["java"] = 0
    if not mobile["ios"]:
        counts["swift"] = 0
    return counts, markers


def detect_platform(root, forced=None):
    counts, markers = count_sources(root)
    android = counts["kotlin"] + counts["java"]
    ios = counts["swift"]
    if forced:
        return forced, counts, markers
    if not android and not ios:
        return None, counts, markers
    if android and ios:
        a = android * (2 if markers["android"] else 1)
        i = ios * (2 if markers["ios"] else 1)
        return ("android" if a >= i else "ios"), counts, markers
    return ("android" if android else "ios"), counts, markers


def scoped_counts(sc, prefixes):
    files = sc.ix.files
    ids = {nid for nid, n in sc.nodes.items() if n["kind"] in ("screen", "dialog")
           and n["file"] in files and in_scope(files[n["file"]], prefixes)}
    edges = [e for e in sc.edges if e["from"] in ids or e["to"] in ids]
    return ids, edges


def try_preset(root, prof, index, prefixes=None):
    sc = Scanner(root, prof, index=index, quiet=True)
    sc.run(screens_only=True)
    ids, edges = scoped_counts(sc, prefixes)
    return sc, len(ids), len(edges)


def marker_hits(index, markers, prefixes):
    return {mk: sum(1 for f in index.files.values() if mk in f.code and in_scope(f, prefixes)) for mk in markers}


def example(f, pos):
    line = f.line_of(pos)
    text = f.lines[line - 1].strip() if line - 1 < len(f.lines) else ""
    return f"{f.rel}:{line}  `{text[:110]}`"


def coverage(sc, named, prefixes):
    if len(named) < 3:
        return None
    ids, _ = scoped_counts(sc, prefixes)
    found = {sc.nodes[i]["cls"] for i in ids}
    return sum(1 for c in named if c.name in found) / len(named)


def mine_base_classes(index, named, known, research):
    """Базовые классы экранов. Если несколько базовых покрывают одни и те же экраны, остаётся самый общий с «экранным» именем."""
    cover, depth = {}, {}
    for c in named:
        anc = index.ancestors(c)
        for i, a in enumerate(dict.fromkeys(anc)):
            if a in TRIVIAL or a == c.name:
                continue
            cover.setdefault(a, set()).add(id(c))
            depth[a] = max(depth.get(a, 0), anc.index(a))
    names = {id(c): c for c in named}
    cands = [a for a, v in cover.items() if (len(v) >= 2 or a in known) and not DATAISH.search(a)]
    cands.sort(key=lambda a: (not SCREEN_BASE_NAME.search(a), -len(cover[a]), -depth[a], a))
    chosen, subsumed, special = [], {}, []
    for a in cands:
        parent = next((b for b in chosen if cover[a] <= cover[b]), None)
        if parent is None:
            chosen.append(a)
            continue
        if a in known or DIALOG_BASE.search(a) or DEBUG_BASE.search(a):
            special.append((a, parent))
        else:
            subsumed.setdefault(parent, []).append(a)
    rows = []
    for a in chosen + [x for x, _ in special]:
        if a in known:
            value = known[a]
        elif DEBUG_BASE.search(a) and any(a == x for x, _ in special):
            value = "exclude" if research else ""
        elif DIALOG_BASE.search(a) and research:
            value = "dialog"
        elif research and SCREEN_BASE_NAME.search(a) and a in chosen:
            value = "screen"
        else:
            value = ""
        ex = [f"{names[i].name} ({names[i].file.rel}:{names[i].line})" for i in sorted(cover[a], key=lambda i: names[i].name)[:3]]
        parent = next((p for x, p in special if x == a), None)
        rows.append({"name": a, "count": len(cover[a]), "examples": ex, "value": value,
                     "parent": parent, "subsumed": sorted(subsumed.get(a, []))})
    covered = set()
    for r in rows:
        if r["value"] in ("screen", "dialog") and r["parent"] is None:
            covered |= cover[r["name"]]
    missed = sorted(names[i].name for i in set(names) - covered)
    return rows[:20], missed


def call_name_before(code, i):
    """Имя вызова, у которого открывающая скобка стоит в позиции i."""
    j = i - 1
    while j >= 0 and code[j] in " \t\n":
        j -= 1
    if j >= 0 and code[j] == ">":
        depth = 0
        while j >= 0:
            if code[j] == ">":
                depth += 1
            elif code[j] == "<":
                depth -= 1
                if depth == 0:
                    j -= 1
                    break
            j -= 1
    m = re.search(r"(?:\b([A-Za-z_]\w*)\s*[?!]?\s*\.\s*)?\b([A-Za-z_]\w*)\s*$", code[max(0, j - 80):j + 1])
    if not m:
        return None
    if m.group(1) and MODAL_RECV.search(m.group(1)):
        return f"{m.group(1)}.{m.group(2)}"
    return m.group(2)


def enclosing_calls(code, pos, limit=600):
    out, depth, i = [], 0, pos - 1
    stop = max(0, pos - limit)
    while i >= stop and len(out) < 4:
        ch = code[i]
        if ch in ")]}":
            depth += 1
        elif ch in "([{":
            if depth:
                depth -= 1
            elif ch == "(":
                name = call_name_before(code, i)
                if name:
                    out.append(name)
            else:
                break
        elif ch in ";" and depth == 0:
            break
        i -= 1
    return out


def useful_call(name, screen_names):
    return name and name not in NOISE and name not in screen_names and not DATAISH.search(name) and len(name) > 2


def mine_nav_calls(index, screen_names, prefixes):
    """Вызовы, внутри которых создаётся экран: forward(XScreen()), Forward(XScreen()), push(vc) после let vc = XViewController()."""
    if not screen_names:
        return []
    rx = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, sorted(screen_names, key=len, reverse=True))) + r")\s*" + FACTORY + r"\(")
    counts, examples = {}, {}
    for f in index.files.values():
        if not in_scope(f, prefixes):
            continue
        code = f.code
        for m in rx.finditer(code):
            before = code[max(0, m.start() - 60):m.start()]
            if DECL_BEFORE.search(before) or re.search(r"\b(?:return|import)\s+$|::\s*$|@\w*\s*$", before):
                continue
            tok = next((t for t in enclosing_calls(code, m.start()) if useful_call(t, screen_names)), None)
            if tok is None:
                var = re.search(r"\b(?:val|var|let)\s+(\w+)\s*(?::[^=\n]+)?=\s*(?:\w+\s*\.\s*)*$", before)
                if var:
                    after = code[m.end():m.end() + 500]
                    use = re.search(r"([A-Za-z_]\w*)\s*\(\s*(?:\w+\s*[:=]\s*)?" + re.escape(var.group(1)) + r"\b", after)
                    if use and useful_call(use.group(1), screen_names):
                        tok = use.group(1)
            if tok is None:
                continue
            counts[tok] = counts.get(tok, 0) + 1
            examples.setdefault(tok, [])
            if len(examples[tok]) < 3:
                examples[tok].append(example(f, m.start()))
    items = sorted(((k, v) for k, v in counts.items() if v >= 2), key=lambda x: (-x[1], x[0]))[:20]
    return [(k, v, examples[k]) for k, v in items]


NAV_FUN = re.compile(r"\b(?:fun|func)\s+(\w+)\s*\(([^()]*)\)")


def mine_navigator_methods(index, screen_types, prefixes):
    """Методы навигатора проекта по его объявлению, а не по частоте вызовов (идея из Understand Anything:
    структура берётся из определений). Навигатор — интерфейс или класс, у которого хотя бы два метода
    принимают экран (параметр с типом экрана или его базового класса). Так находятся и редкие операции
    со стеком — newRoot, replace, backTo, — которые вызываются в фиче один раз и иначе не попадают в анкету."""
    found = {}
    for lst in index.classes.values():
        for c in lst:
            if c.body_start is None:
                continue
            body = c.file.code[c.body_start:c.body_end]
            meths = []
            for m in NAV_FUN.finditer(body):
                types = {re.sub(r"[?!<].*", "", t.split(":")[-1].strip()).split(".")[-1] for t in m.group(2).split(",") if ":" in t}
                if types & screen_types:
                    meths.append(m.group(1))
            if len(set(meths)) >= 2:
                for name in meths:
                    found.setdefault(name, f"{c.name} ({c.file.rel}:{c.line})")
    rows = []
    for name, decl in sorted(found.items()):
        rx = re.compile(r"\.\s*" + re.escape(name) + r"\s*\(")
        cnt, ex = 0, []
        for f in index.files.values():
            if not in_scope(f, prefixes):
                continue
            for m in rx.finditer(f.code):
                cnt += 1
                if len(ex) < 2:
                    ex.append(example(f, m.start()))
        rows.append((name, cnt, [f"объявлен в {decl}"] + ex))
    return rows


def mine_methods(index, rx, covered, prefixes, name_filter=None):
    counts, examples = {}, {}
    for f in index.files.values():
        if not in_scope(f, prefixes):
            continue
        for m in rx.finditer(f.code):
            meth = m.group(2)
            if meth in NOISE or len(meth) < 3 or (name_filter and not name_filter(meth)):
                continue
            counts[meth] = counts.get(meth, 0) + 1
            examples.setdefault(meth, [])
            if len(examples[meth]) < 3:
                examples[meth].append(example(f, m.start()))
    items = sorted(((k, v) for k, v in counts.items() if v >= 2 and not covered(k)), key=lambda x: (-x[1], x[0]))[:12]
    return [(k, v, examples[k]) for k, v in items]


def preset_marker_type(token, prof):
    for rx, t in reversed((prof.get("navigation") or {}).get("markers") or []):
        if re.fullmatch(r"(?:" + rx + r")", token):
            return t
    return None


def guess_nav_type(token):
    for rx, t in NAV_WORD:
        if rx.search(token):
            return t
    return ""


def last_word(name):
    m = re.search(r"[A-Z][a-z0-9]*$", name)
    return m.group(0) if m else None


def mine_entries(sc, prefixes):
    """Классы, где навигация есть, а экрана-владельца нет: API фич (XxxImpl : Xxx<Слово>) и навигаторы."""
    api, owners = {}, {}
    for u in sc.unresolved:
        f = sc.ix.files.get(u["file"])
        if f is None or not in_scope(f, prefixes):
            continue
        c = sc.class_at(f, f.pos_of_line(u["line"]))
        if c is None:
            continue
        words = [last_word(p) for p in c.parents if last_word(p)]
        if c.name.endswith("Impl") and words:
            bucket, key = api, words[0]
        else:
            bucket, key = owners, last_word(c.name)
        if not key:
            continue
        row = bucket.setdefault(key, {"count": 0, "classes": []})
        row["count"] += 1
        label = f"{c.name} ({f.rel}:{c.line})" + (f" : {', '.join(c.parents[:2])}" if c.parents else "")
        if label not in row["classes"] and len(row["classes"]) < 3:
            row["classes"].append(label)
    pick = lambda d: sorted(((k, v) for k, v in d.items() if v["count"] >= 2), key=lambda x: (-x[1]["count"], x[0]))[:10]
    return pick(api), pick(owners)


def mine_endpoint_keys(index, prefixes, prof):
    known = [re.compile(x) for x in (prof.get("network") or {}).get("endpoint_regex") or []]
    counts, examples = {}, {}
    for f in index.files.values():
        if not in_scope(f, prefixes):
            continue
        for m in ENDPOINT_KEY.finditer(f.code):
            key, val = m.group(1), m.group(2)
            if val.startswith('"') and ("/" not in val or "://" in val):
                continue
            if any(rx.search(f'{key} = "/a/b"') for rx in known):
                continue
            counts[key] = counts.get(key, 0) + 1
            examples.setdefault(key, [])
            if len(examples[key]) < 3:
                examples[key].append(example(f, m.start()))
    items = sorted(((k, v) for k, v in counts.items() if v >= 2), key=lambda x: (-x[1], x[0]))[:8]
    return [(k, v, examples[k]) for k, v in items]


def parse_scope(root, scope):
    if not scope or scope == ["all"]:
        return None, None
    for s in scope:
        if not os.path.isdir(os.path.join(root, s)):
            return None, f"каталог {s} не найден. Список фич: profile_tool.py features"
    return scope_prefixes(scope), None


def platform_index(root, platform):
    base = profiles.resolve(profiles.load_preset(platform + "-base"))
    src = base.get("sources") or {}
    return Index(root, base["languages"], {}, skip_dirs=src.get("skip_dirs"), skip_parts=src.get("skip_parts"))


def cmd_features(args, root):
    try:
        prof, src = profiles.load(root, args.profile_out)
        platform = prof["platform"]
        index = Index(root, prof["languages"], prof.get("modules") or {},
                      skip_dirs=(prof.get("sources") or {}).get("skip_dirs"),
                      skip_parts=(prof.get("sources") or {}).get("skip_parts"))
    except profiles.ProfileError:
        platform, _, _ = detect_platform(root, args.platform)
        if platform is None:
            print(NOT_MOBILE)
            return 2
        index = platform_index(root, platform)
        prof = None
    counts, files = {}, {}
    for f in index.files.values():
        files[f.feature] = files.get(f.feature, 0) + 1
    for c in screenish_classes(index, platform, None, prof):
        counts[c.file.feature] = counts.get(c.file.feature, 0) + 1
    print("Фичи (путь для --scope; классов с «экранными» именами; файлов исходников):")
    for feat in sorted(files, key=lambda x: (-counts.get(x, 0), -files[x], x)):
        if counts.get(feat) or files[feat] >= 5:
            print(f"  {feat}  —  {counts.get(feat, 0)}  ({files[feat]} файлов)")
    return 0


def write_detect_md(path, ctx):
    a = ctx["answers"]
    md = ["# Подбор профиля app-map", "",
          f"Платформа: **{ctx['platform']}**. Scope: **{ctx['scope_label']}**. "
          f"Классов с «экранными» именами в scope: {len(ctx['named'])}.", "",
          "## Пресеты", "",
          "| пресет | экраны | переходы | покрытие | что это |", "|---|---|---|---|---|"]
    for r in ctx["results"]:
        cov = "—" if r["cov"] is None else f"{round(r['cov'] * 100)}%"
        md.append(f"| `{r['id']}` | {r['screens']} | {r['edges']} | {cov} | {r['title']} |")
    md += ["", "Покрытие — какая доля классов с «экранными» именами в scope распознана пресетом как экраны.", ""]
    if ctx["research"]:
        md += [f"**Ни один пресет не подходит этому коду** (лучшее покрытие меньше 50%). Включён режим исследования: "
               f"основа профиля — `{a['preset']}`, базовые классы экранов и вызовы навигации найдены в коде и отмечены в анкете заранее. "
               "Твоя задача — проверить отметки по примерам и снять явно ошибочные.", ""]
    else:
        md += [f"Выбран `{a['preset']}`" + (f", дополнительно `{'`, `'.join(a['also_presets'])}`" if a["also_presets"] else "") + ".", ""]
    md += [f"С анкетой как есть: экранов в scope {ctx['trial'][0]}, переходов {ctx['trial'][1]}.", "",
           "## Как проверять анкету `profile.answers.json`", "",
           "Меняй только то, что явно видно в примерах ниже. Не уверен — оставь как есть. Ключи не добавляй и не удаляй.", "",
           "### 1. `screen_base_classes` — базовые классы экранов", "",
           "Значения: `\"screen\"` — наследники это экраны; `\"dialog\"` — диалоги или шторки; "
           "`\"exclude\"` — наследники НЕ экраны, хотя их базовый класс отмечен (отладочные, тестовые); `\"\"` — не экран.", ""]
    for r in ctx["bases"]:
        extra = f" Подвид `{r['parent']}`." if r["parent"] else ""
        if r["subsumed"]:
            extra += f" Включает промежуточные базовые: {', '.join('`' + x + '`' for x in r['subsumed'][:8])}."
        md.append(f"- `{r['name']}` — наследников: {r['count']}. Сейчас: `{a['screen_base_classes'][r['name']] or '—'}`.{extra} "
                  f"Примеры: " + "; ".join(r["examples"]))
    if not ctx["bases"]:
        md.append("- кандидатов нет")
    if ctx["missed"]:
        md += ["", f"Классы с «экранными» именами, которые не покрыты отмеченными базовыми ({len(ctx['missed'])}): "
               + ", ".join(f"`{x}`" for x in ctx["missed"][:15]) + (" …" if len(ctx["missed"]) > 15 else "")]
    md += ["", "### 2. `navigation_calls` — вызовы, внутри которых создаётся экран", "",
           "Значение — что делает вызов: `forward` (открыть поверх), `replace` (заменить текущий), `clear` (очистить стек и открыть), `clear_to_root` (сохранить корень текущего стека и открыть), "
           "`back` (вернуться к экрану, который уже в стеке: backTo, popTo), `dialog` (диалог/шторка/модально), `tab` (вкладка), `provide` (экран отдают как значение, без навигации), "
           "`none` (это НЕ навигация: превью, тест, DI-регистрация), `\"\"` — не знаю.", ""]
    for tok, cnt, ex in ctx["navs"]:
        hint = guess_nav_type(tok)
        cur = a["navigation_calls"][tok]
        md.append(f"- `{tok}` — {cnt} раз. Сейчас: `{cur or '—'}`." + (f" Подсказка по имени: `{hint}`." if hint and not cur else "") + " Примеры:")
        md += [f"    - {e}" for e in ex]
    if not ctx["navs"]:
        md.append("- кандидатов нет")
    md += ["", "### 3. `analytics_methods` — методы, которые отправляют события аналитики", "",
           "Только методы, которые пресет пока не распознаёт. `true` — если в примерах первым аргументом идёт имя события (строка, константа или enum).", ""]
    for m, cnt, ex in ctx["anal"]:
        md.append(f"- `{m}` — {cnt} раз. Примеры:")
        md += [f"    - {e}" for e in ex]
    if not ctx["anal"]:
        md.append("- кандидатов нет")
    md += ["", "### 4. `toggle_methods` — методы проверки фича-тогглов", "",
           "`true` — если метод проверяет, включён ли тоггл, и первым аргументом идёт его идентификатор.", ""]
    for m, cnt, ex in ctx["togs"]:
        md.append(f"- `{m}` — {cnt} раз. Примеры:")
        md += [f"    - {e}" for e in ex]
    if not ctx["togs"]:
        md.append("- кандидатов нет")
    md += ["", "### 5. `feature_api_parents` — API фич", "",
           "Классы `XxxImpl`, которые реализуют интерфейс фичи и открывают её экраны. Их методы вызывают из других модулей, "
           "на карте они станут точками входа в фичу. Ключ — последнее слово имени интерфейса. "
           "`true` — если в примерах интерфейс это публичный API фичи (Feature, Api, Router, Navigator и т.п.).", ""]
    for k, v in ctx["api_rows"]:
        md.append(f"- `{k}` — мест навигации: {v['count']}. Примеры: " + "; ".join(v["classes"]))
    if not ctx["api_rows"]:
        md.append("- кандидатов нет")
    md += ["", "### 6. `entry_class_suffixes` — классы-навигаторы без экрана", "",
           "Классы, которые открывают экраны, но сами экраном не являются и к экрану не привязаны. Ключ — последнее слово имени класса. "
           "`true` — если это навигатор, роутер, координатор или другая точка входа; на карте их методы станут точками входа.", ""]
    for k, v in ctx["owner_rows"]:
        md.append(f"- `{k}` — мест навигации: {v['count']}. Примеры: " + "; ".join(v["classes"]))
    if not ctx["owner_rows"]:
        md.append("- кандидатов нет")
    md += ["", "### 7. `endpoint_keys` — где в коде указан адрес сетевого запроса", "",
           "`true` — если в примерах значение это путь API (`\"/v1/...\"`) или константа метода сервера.", ""]
    for k, v, ex in ctx["endpoints"]:
        md.append(f"- `{k}` — {v} раз. Примеры:")
        md += [f"    - {e}" for e in ex]
    if not ctx["endpoints"]:
        md.append("- кандидатов нет")
    md += ["", "### 8. `feature_regex` — группировка экранов по фичам (обычно оставить пустым)", "",
           "Сейчас экраны группируются так (фича — число экранов):", ""]
    for feat, cnt in ctx["feats"][:25]:
        md.append(f"- `{feat}` — {cnt}")
    md += ["", "Если группировка устраивает, оставь `\"\"`. Менять только по просьбе пользователя.", ""]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(md) + "\n")


def cmd_detect(args, root):
    platform, counts, markers = detect_platform(root, args.platform)
    if platform is None:
        print(NOT_MOBILE)
        return 2
    prefixes, err = parse_scope(root, args.scope)
    if err:
        print(f"ОШИБКА: {err}")
        return 2
    work = os.path.join(root, args.work)
    os.makedirs(work, exist_ok=True)
    answers_path = os.path.join(work, "profile.answers.json")
    if os.path.isfile(answers_path) and not args.force:
        print(f"Анкета уже есть: {util.relpath(answers_path, root)}. Не перезаписываю, чтобы не потерять правки.")
        print("Дальше: profile_tool.py apply. Начать заново: profile_tool.py detect --force")
        return 0
    scope_label = "все приложение" if prefixes is None else ", ".join(args.scope)
    print(f"Платформа: {platform} (файлов: Kotlin {counts['kotlin']}, Java {counts['java']}, Swift {counts['swift']}). Scope: {scope_label}")
    if platform == "android" and counts["swift"]:
        print("  Swift-исходники тоже есть. Для карты iOS-части: profile_tool.py detect --platform ios --force")
    if platform == "ios" and counts["kotlin"] + counts["java"]:
        print("  Kotlin/Java-исходники тоже есть. Для карты Android-части: profile_tool.py detect --platform android --force")

    all_presets = [p for p in profiles.list_presets() if profiles.resolve(p).get("platform") == platform]
    templates = [p for p in all_presets if p.get("template")]
    presets = [p for p in all_presets if not p.get("template")]
    print("Индексирую исходники...", flush=True)
    index = platform_index(root, platform)
    print(f"  файлов: {len(index.files)}, классов: {sum(len(v) for v in index.classes.values())}")
    named = screenish_classes(index, platform, prefixes)
    results = []
    for p in presets:
        prof = profiles.resolve(p)
        sc, ns, ne = try_preset(root, prof, index, prefixes)
        hits = marker_hits(index, (prof.get("detect") or {}).get("code_markers") or [], prefixes)
        cov = coverage(sc, named, prefixes)
        score = (cov if cov is not None else (1.0 if ns else 0.0)) * 1000 + ns * 2 + ne + min(sum(hits.values()), 20)
        results.append({"id": p["id"], "title": p.get("title", ""), "screens": ns, "edges": ne, "cov": cov,
                        "score": score, "prof": prof, "sc": sc})
    results.sort(key=lambda r: -r["score"])
    best = results[0]
    research = best["screens"] == 0 or (best["cov"] is not None and best["cov"] < 0.5)
    also = [r["id"] for r in results if r is not best and r["screens"] >= 3 and r["edges"] >= 1]
    primary = best["id"]
    if research:
        if templates:
            primary = templates[0]["id"]
            also = [r["id"] for r in results if r["screens"] >= 3 and r["edges"] >= 1]
    print()
    print("Пресеты (экраны / переходы / покрытие экранных классов в scope):")
    for r in results:
        cov = "—" if r["cov"] is None else f"{round(r['cov'] * 100)}%"
        print(f"  {r['id']:<28} {r['screens']:>4} / {r['edges']:<4} / {cov:>4}  {r['title']}")
    if research:
        print(f"Ни один пресет не покрывает код (классов с «экранными» именами в scope: {len(named)}). Режим исследования.")
    print(f"Основа профиля: {primary}" + (f"; также: {', '.join(also)}" if also else ""))

    chosen = [profiles.resolve({"extends": also + [primary]})]
    known_bases = dict((chosen[0].get("screens") or {}).get("base_classes") or {})
    for x in (chosen[0].get("screens") or {}).get("exclude_base_classes") or []:
        known_bases.setdefault(x, "exclude")
    bases, _ = mine_base_classes(index, named, known_bases, research)

    answers = {"preset": primary, "also_presets": also, "screen_base_classes": {}, "navigation_calls": {},
               "analytics_methods": {}, "toggle_methods": {}, "feature_api_parents": {}, "entry_class_suffixes": {},
               "endpoint_keys": {}, "feature_regex": ""}
    for r in bases:
        answers["screen_base_classes"][r["name"]] = r["value"]

    marked = {k for k, v in answers["screen_base_classes"].items() if v in ("screen", "dialog")}
    screen_names = {c.name for c in named if not marked or marked & set(index.ancestors(c))}
    for r in [best] + [r for r in results if r["id"] in also]:
        screen_names.update(n["cls"] for n in r["sc"].nodes.values() if n["kind"] in ("screen", "dialog"))
    navs = mine_nav_calls(index, screen_names, prefixes)
    screen_types = set(screen_names) | {k for k, v in answers["screen_base_classes"].items() if v in ("screen", "dialog")}
    have = {t for t, _, _ in navs}
    navs += [r for r in mine_navigator_methods(index, screen_types, prefixes) if r[0] not in have]
    for tok, cnt, ex in navs:
        t = preset_marker_type(tok, chosen[0])
        if research and guess_nav_type(tok):
            t = guess_nav_type(tok)
        answers["navigation_calls"][tok] = t or ""
    send_rx = [re.compile(x) for x in (chosen[0].get("analytics") or {}).get("send_regex") or []]
    anal = mine_methods(index, ANALYTIC_RECV, lambda m: any(rx.search(f'{m}("Some Event")') for rx in send_rx), prefixes,
                        lambda m: not re.match(r"on[A-Z]|handle|[A-Z]", m))
    tg_rx = [re.compile(x) for x in (chosen[0].get("toggles") or {}).get("call_regex") or []]
    togs = mine_methods(index, TOGGLE_RECV, lambda m: any(rx.search(f"featureFlags.{m}(X)") for rx in tg_rx), prefixes,
                        lambda m: bool(BOOLISH.match(m)))
    for m, cnt, ex in anal:
        answers["analytics_methods"][m] = False
    for m, cnt, ex in togs:
        answers["toggle_methods"][m] = False

    for k, v, ex in mine_endpoint_keys(index, prefixes, chosen[0]):
        answers["endpoint_keys"][k] = bool(research and re.search(r"(?i)endpoint", k))

    prof, errors = build_profile(answers)
    trial_sc, tn, te = try_preset(root, profiles.resolve(prof), index, prefixes)
    api_rows, owner_rows = mine_entries(trial_sc, prefixes)
    for k, v in api_rows:
        answers["feature_api_parents"][k] = True
    for k, v in owner_rows:
        answers["entry_class_suffixes"][k] = bool(NAV_OWNER.match(k))
    if api_rows or owner_rows:
        prof, errors = build_profile(answers)
        trial_sc, tn, te = try_preset(root, profiles.resolve(prof), index, prefixes)
    endpoints = mine_endpoint_keys(index, prefixes, chosen[0])
    ids, _ = scoped_counts(trial_sc, prefixes)
    found = {trial_sc.nodes[i]["cls"] for i in ids}
    excluded = {k for k, v in answers["screen_base_classes"].items() if v == "exclude"}
    missed = sorted({c.name for c in named if not excluded & set(index.ancestors(c))} - found)
    feats = {}
    for i in ids:
        feats[trial_sc.nodes[i]["feature"]] = feats.get(trial_sc.nodes[i]["feature"], 0) + 1

    ctx = {"platform": platform, "scope_label": scope_label, "named": named, "results": results, "research": research,
           "answers": answers, "bases": bases, "missed": missed, "navs": navs, "anal": anal, "togs": togs,
           "api_rows": api_rows, "owner_rows": owner_rows, "endpoints": endpoints,
           "trial": (tn, te), "feats": sorted(feats.items(), key=lambda x: (-x[1], x[0]))}
    write_detect_md(os.path.join(work, "detect.md"), ctx)
    with open(answers_path, "w", encoding="utf-8") as fh:
        json.dump(answers, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(f"С анкетой как есть: экранов в scope {tn}, переходов {te}")
    print()
    print(f"Отчёт: {util.relpath(os.path.join(work, 'detect.md'), root)}")
    print(f"Анкета: {util.relpath(answers_path, root)}")
    if tn == 0:
        print("ВНИМАНИЕ: экраны не найдены даже исследованием. Покажи пользователю detect.md и спроси, какие классы являются экранами.")
    elif research:
        print("Анкета заполнена исследованием кода. Проверь отметки по примерам в отчёте, затем profile_tool.py apply")
    else:
        print("Дальше: проверь анкету по отчёту (меняй только явное), затем profile_tool.py apply")
    return 0


def build_profile(answers):
    errors = []
    preset = answers.get("preset")
    try:
        profiles.load_preset(preset)
    except profiles.ProfileError as e:
        errors.append(str(e))
        return None, errors
    extends = [p for p in answers.get("also_presets") or [] if p != preset] + [preset]
    prof = {"id": "project", "title": "Профиль проекта (собран profile_tool.py apply)", "extends": extends}
    resolved = profiles.resolve({"extends": extends})
    known = (resolved.get("screens") or {}).get("base_classes") or {}
    bases, excl = {}, []
    known_excl = set((resolved.get("screens") or {}).get("exclude_base_classes") or [])
    for k, v in (answers.get("screen_base_classes") or {}).items():
        if v in ("screen", "dialog"):
            if known.get(k) != v:
                bases[k] = v
        elif v == "exclude":
            if k not in known_excl:
                excl.append(k)
        elif v == "":
            if k in known:
                excl.append(k)
        else:
            errors.append(f"screen_base_classes.{k}: допустимо \"screen\", \"dialog\", \"exclude\" или \"\"")
    if bases or excl:
        prof["screens"] = {}
        if bases:
            prof["screens"]["base_classes"] = bases
        if excl:
            prof["screens"]["exclude_base_classes"] = excl
    markers = []
    for k, v in (answers.get("navigation_calls") or {}).items():
        if v not in NAV_CHOICES:
            allowed = ", ".join(x or '""' for x in NAV_CHOICES)
            errors.append(f"navigation_calls.{k}: допустимо {allowed}")
            continue
        if v and preset_marker_type(k, resolved) != v:
            markers.append([r"\b" + re.escape(k) + r"\b", v])
    if markers:
        prof["navigation"] = {"markers": markers}
    sends = []
    for k, v in (answers.get("analytics_methods") or {}).items():
        if not isinstance(v, bool):
            errors.append(f"analytics_methods.{k}: допустимо true или false")
        elif v:
            sends.append(r"\b" + re.escape(k) + r"\s*\(\s*" + LABEL + TOKEN)
    if sends:
        prof["analytics"] = {"send_regex": sends}
    calls = []
    for k, v in (answers.get("toggle_methods") or {}).items():
        if not isinstance(v, bool):
            errors.append(f"toggle_methods.{k}: допустимо true или false")
        elif v:
            calls.append(r"\b\w+\s*[?!]?\s*\.\s*" + re.escape(k) + r"\s*\(\s*(?:\w+\s*:\s*)?([^()]{1,80}?)\s*\)")
    if calls:
        prof["toggles"] = {"call_regex": calls}
    entries = {}
    parents = []
    for k, v in (answers.get("feature_api_parents") or {}).items():
        if not isinstance(v, bool):
            errors.append(f"feature_api_parents.{k}: допустимо true или false")
        elif v:
            parents.append(k)
    if parents:
        entries["feature_api"] = {"class_suffix": "Impl", "parent_suffixes": parents}
    suffixes = []
    for k, v in (answers.get("entry_class_suffixes") or {}).items():
        if not isinstance(v, bool):
            errors.append(f"entry_class_suffixes.{k}: допустимо true или false")
        elif v:
            suffixes.append(k)
    if suffixes:
        entries["app_class_suffixes"] = suffixes
    if entries:
        prof["entries"] = entries
    eps = []
    for k, v in (answers.get("endpoint_keys") or {}).items():
        if not isinstance(v, bool):
            errors.append(f"endpoint_keys.{k}: допустимо true или false")
        elif v:
            eps.append(r"\b" + re.escape(k) + r"\s*[=:]\s*(?P<ep>\"[^\"\n]*\"|[A-Z][A-Z0-9_]{2,}\b)")
    if eps:
        prof["network"] = {"endpoint_regex": eps}
    fr = answers.get("feature_regex") or ""
    if fr:
        try:
            if re.compile(fr).groups < 1:
                errors.append("feature_regex: нужна группа (...) с путём фичи")
            else:
                prof["modules"] = {"feature_regex": fr}
        except re.error as e:
            errors.append(f"feature_regex: неверное регулярное выражение ({e})")
    return prof, errors


def cmd_apply(args, root):
    answers_path = os.path.join(root, args.work, "profile.answers.json")
    try:
        with open(answers_path, encoding="utf-8") as fh:
            answers = json.load(fh)
    except OSError:
        print("ОШИБКА: анкеты нет. Сначала выполни profile_tool.py detect")
        return 2
    except ValueError as e:
        print(f"ОШИБКА: анкета — неверный JSON ({e}). Исправь файл {util.relpath(answers_path, root)}")
        return 2
    prof, errors = build_profile(answers)
    if errors:
        print("ОШИБКА: в анкете есть неверные значения:")
        for e in errors:
            print(f"  - {e}")
        return 2
    resolved = profiles.resolve(prof)
    verr = profiles.validate(resolved)
    if verr:
        print("ОШИБКА: профиль не прошёл проверку:")
        for e in verr:
            print(f"  - {e}")
        return 2
    print("Пробный прогон...", flush=True)
    index = Index(root, resolved["languages"], resolved.get("modules") or {},
                  skip_dirs=(resolved.get("sources") or {}).get("skip_dirs"),
                  skip_parts=(resolved.get("sources") or {}).get("skip_parts"))
    _, ns_base, ne_base = try_preset(root, profiles.resolve({"extends": prof["extends"]}), index)
    sc, ns, ne = try_preset(root, resolved, index)
    out = os.path.join(root, args.profile_out or profiles.GENERATED_PROFILE)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(prof, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(f"Профиль: {' → '.join(resolved['chain'])}")
    print(f"Экранов {ns}, переходов {ne} (только пресет: экранов {ns_base}, переходов {ne_base})")
    print(f"Сохранён: {util.relpath(out, root)}")
    if ns == 0:
        print("ВНИМАНИЕ: экраны не найдены. Покажи пользователю отчёт detect.md и спроси, какие классы в проекте являются экранами.")
        return 1
    if ns < ns_base:
        print("ВНИМАНИЕ: с анкетой экранов меньше, чем у пресета. Проверь значения \"\" в screen_base_classes.")
    print("Чтобы команда использовала этот профиль без повторного подбора, его можно положить в .gigacode/app-map.profile.json")
    return 0


def cmd_show(args, root):
    try:
        prof, src = profiles.load(root)
    except profiles.ProfileError as e:
        print(f"ОШИБКА: {e}")
        return 2
    print(f"Профиль: {src}")
    print(f"Цепочка: {' → '.join(prof['chain'])}, платформа {prof['platform']}, языки {', '.join(prof['languages'])}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Подбор профиля app-map под мобильный проект")
    ap.add_argument("command", choices=["features", "detect", "apply", "show"])
    ap.add_argument("--root", default=".", help="корень репозитория")
    ap.add_argument("--scope", nargs="+", default=None, help="detect: пути фич (как в features) или all")
    ap.add_argument("--platform", choices=["android", "ios"], help="принудительно выбрать платформу")
    ap.add_argument("--force", action="store_true", help="detect: перезаписать анкету")
    ap.add_argument("--work", default=WORK, help="каталог отчёта и анкеты")
    ap.add_argument("--profile-out", default=None, help="apply: куда записать профиль (по умолчанию build/app-map/profile.json)")
    args = ap.parse_args()
    util.setup_console()
    args.scope = util.norm_scope(args.scope)
    root = os.path.abspath(args.root)
    return {"features": cmd_features, "detect": cmd_detect, "apply": cmd_apply, "show": cmd_show}[args.command](args, root)


if __name__ == "__main__":
    sys.exit(main())
