"""Историчность карт app-map: кеш ответов модели, снимки прошлых сборок и сравнение карт.

Где что лежит (рядом с каталогами карт, по умолчанию build/app-map/):
    _cache/answers.json          — принятые ответы модели по всем картам и веткам.
                                   Ключ — устойчивый id элемента, рядом отпечаток кода задания.
                                   Если код задания не изменился, ответ берётся отсюда и модель его не видит.
    <карта>/history/*.json       — прошлые app-map.json этой карты (последние HISTORY_KEEP).
    <карта>/work/_items.json     — какие задания выданы в пакетах и с какими отпечатками.
"""

import glob
import hashlib
import json
import os
import re
import shutil

HISTORY_KEEP = 20
VERSIONS_KEEP = 5
LINE_PREFIX = re.compile(r"^\s*\d+\| ", re.M)
FILE_LINE = re.compile(r"(\.(?:kt|java|swift|xml)):\d+")


def facts_hash(facts):
    body = {k: facts.get(k) for k in ("nodes", "edges", "unresolved")}
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def task_fp(text):
    """Отпечаток задания без номеров строк: сдвиг кода выше по файлу не делает ответ устаревшим."""
    norm = FILE_LINE.sub(r"\1", LINE_PREFIX.sub("", text))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def stable_key(kind, obj):
    if kind == "screen":
        return f"screen:{obj['id']}"
    if kind == "edge":
        return f"edge:{obj['from']}>{obj['to']}:{obj['type']}" + (f":{obj['popTo']}:{bool(obj.get('inclusive'))}" if obj.get("popTo") else "")
    return f"unresolved:{obj.get('context', '')}>{obj['target']}:{obj['type']}"


def cache_path(map_dir):
    return os.path.join(os.path.dirname(os.path.abspath(map_dir)), "_cache", "answers.json")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, data, indent=1):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def load_store(map_dir):
    data = read_json(cache_path(map_dir), {})
    return data if isinstance(data, dict) else {}


def save_store(map_dir, store):
    write_json(cache_path(map_dir), store)


def filled(v):
    return isinstance(v, dict) and any(isinstance(x, str) and x.strip() for x in v.values())


def versions(store, stable):
    """Ответы элемента, новые первыми. В кеше хранится несколько версий: ветки с разным кодом не вытесняют друг друга."""
    rec = store.get(stable)
    return rec.get("versions") or [] if isinstance(rec, dict) else []


def lookup(store, stable, fp):
    """(ответ для этого отпечатка или None, последний ответ или None)."""
    vs = versions(store, stable)
    exact = next((v["answer"] for v in vs if v.get("fp") == fp), None)
    return exact, (vs[0]["answer"] if vs else None)


def remember(store, stable, fp, answer):
    vs = [v for v in versions(store, stable) if v.get("fp") != fp]
    store[stable] = {"versions": ([{"fp": fp, "answer": answer}] + vs)[:VERSIONS_KEEP]}


def harvest(work, store):
    """Переносит заполненные ответы из work/ в кеш. Возвращает число новых или изменённых ответов."""
    items = (read_json(os.path.join(work, "_items.json"), {}) or {}).get("items") or {}
    if not items:
        return 0
    count = 0
    for path in sorted(glob.glob(os.path.join(work, "*.answers.json"))):
        data = read_json(path, {})
        if not isinstance(data, dict):
            continue
        for key, val in data.items():
            meta = items.get(key)
            if not meta or not filled(val):
                continue
            if lookup(store, meta["stable"], meta["fp"])[0] == val:
                continue
            remember(store, meta["stable"], meta["fp"], val)
            count += 1
    return count


def node_sig(n):
    return {
        "события": sorted({e["name"] for e in n.get("events") or []}),
        "запросы": sorted({e["endpoint"] for e in n.get("endpoints") or []}),
        "тогглы": sorted(set(n.get("toggles") or [])),
        "ViewModel": sorted({v["cls"] for v in n.get("vms") or []}),
    }


def edge_key(e):
    return f"{e['from']}>{e['to']}:{e['type']}"


def diff_maps(old, new):
    """Сравнивает две карты (app-map.json). Помечает узлы и переходы новой карты полем change."""
    old_nodes = {n["id"]: n for n in old.get("nodes") or []}
    new_nodes = {n["id"]: n for n in new["nodes"]}
    added, changed, removed = [], [], []
    for nid, n in new_nodes.items():
        n.pop("change", None)
        n.pop("changeNotes", None)
        o = old_nodes.get(nid)
        if o is None:
            n["change"] = "added"
            added.append(nid)
            continue
        a, b = node_sig(o), node_sig(n)
        notes = []
        for k in b:
            plus = [x for x in b[k] if x not in a[k]]
            minus = [x for x in a[k] if x not in b[k]]
            if plus:
                notes.append(f"{k}: +{len(plus)} ({', '.join(plus[:3])}{'…' if len(plus) > 3 else ''})")
            if minus:
                notes.append(f"{k}: −{len(minus)} ({', '.join(minus[:3])}{'…' if len(minus) > 3 else ''})")
        if notes:
            n["change"] = "changed"
            n["changeNotes"] = notes
            changed.append(nid)
    for nid, o in old_nodes.items():
        if nid not in new_nodes:
            removed.append({"id": nid, "title": o.get("title") or nid, "kind": o.get("kind"), "inScope": bool(o.get("inScope"))})
    old_edges = {edge_key(e): e for e in old.get("edges") or []}
    new_keys = set()
    e_added, e_removed = [], []
    for e in new["edges"]:
        e.pop("change", None)
        k = edge_key(e)
        new_keys.add(k)
        if k not in old_edges:
            e["change"] = "added"
            e_added.append(k)
    for k, e in old_edges.items():
        if k not in new_keys:
            fo, to = old_nodes.get(e["from"], {}), old_nodes.get(e["to"], {})
            e_removed.append({"from": e["from"], "to": e["to"], "type": e["type"],
                              "fromTitle": fo.get("title") or e["from"], "toTitle": to.get("title") or e["to"]})
    om = old.get("meta") or {}
    return {
        "base": {k: om.get(k) for k in ("commit", "branch", "generatedAt", "version")},
        "nodesAdded": added, "nodesChanged": changed, "nodesRemoved": removed,
        "edgesAdded": e_added, "edgesRemoved": e_removed,
    }


def snapshot_name(meta):
    stamp = re.sub(r"[^0-9]", "", (meta.get("generatedAt") or "")[:19]) or "unknown"
    commit = re.sub(r"[^\w]", "", meta.get("commit") or "") or "nogit"
    return f"{stamp}_{commit}.json"


def snapshot(map_dir, path, meta):
    """Кладёт прошлую app-map.json в history/ и оставляет последние HISTORY_KEEP снимков."""
    hist = os.path.join(map_dir, "history")
    os.makedirs(hist, exist_ok=True)
    name = snapshot_name(meta)
    shutil.copyfile(path, os.path.join(hist, name))
    for old in sorted(glob.glob(os.path.join(hist, "*.json")))[:-HISTORY_KEEP]:
        try:
            os.remove(old)
        except OSError:
            pass
    return name


def diff_summary(diff, screen_ids):
    scr = lambda ids: sum(1 for i in ids if i in screen_ids)
    rm = sum(1 for r in diff["nodesRemoved"] if r["kind"] in ("screen", "dialog") and r["inScope"])
    return (f"экраны +{scr(diff['nodesAdded'])} −{rm} изменено {scr(diff['nodesChanged'])}, "
            f"переходы +{len(diff['edgesAdded'])} −{len(diff['edgesRemoved'])}")
