"""Validated application-start paths, separate from scanner facts."""
import copy
import json
import os
import re
from pathlib import Path

URI = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://[^\s/?#]+(?:[^\s]*)$")

def is_full_uri(value):
    return isinstance(value, str) and URI.fullmatch(value) is not None

TYPES = {"forward", "clear", "replace", "tab", "toggle", "provide"}

def integrate(facts, directory):
    path = Path(directory) / "startup.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    meta = facts["meta"]
    if data.get("commit") != meta.get("commit") or data.get("branch") != meta.get("branch"):
        raise ValueError("startup.json: ветка/коммит не совпадают с facts.json")
    global_path = Path(directory).parent / "_startup_graph" / "facts.json"
    global_facts = json.loads(global_path.read_text(encoding="utf-8"))
    for key in ("commit", "branch", "profile"):
        if global_facts["meta"].get(key) != meta.get(key):
            raise ValueError("глобальные факты не совпадают: " + key)
    if data.get("globalFactsHash") != global_facts["meta"].get("factsHash"):
        raise ValueError("startup.json: глобальные факты изменились")
    if global_facts["meta"].get("scope") != ["all"]:
        raise ValueError("startup.json: требуется глобальный scope all")
    index = {n["id"]: n for n in global_facts["nodes"] if n["kind"] in ("screen", "dialog")}
    local = {n["id"]: n for n in facts["nodes"]}
    def sources(items):
        if not isinstance(items, list) or not items:
            raise ValueError("startup.json: отсутствуют источники")
        for item in items:
            file, sep, line = item.rpartition(":")
            p = Path(file)
            if not sep or not line.isdigit() or int(line) < 1 or p.is_absolute() or ".." in p.parts or not p.is_file():
                raise ValueError("startup.json: неверный источник " + str(item))
            with p.open(encoding="utf-8") as fh:
                if not any(i == int(line) for i, _ in enumerate(fh, 1)):
                    raise ValueError("startup.json: строка вне файла " + item)
        return items
    def node(nid):
        if nid not in index and nid not in local:
            raise ValueError("startup.json: неизвестный экран " + nid)
        if nid not in local:
            n = copy.deepcopy(index[nid])
            n["inScope"] = False
            facts["nodes"].append(n)
            local[nid] = n
        n = local[nid]
        if n["kind"] not in ("screen", "dialog"):
            raise ValueError("startup.json: не экран " + nid)
        if not n.get("inScope"):
            n["startupContext"] = True
            if nid in data.get("titles", {}):
                n["title"] = data["titles"][nid]
                n["titleBy"] = "llm"
        for key in ("events", "endpoints", "toggles", "vms"):
            n.setdefault(key, [])
        return n
    roots = set()
    for root in data["roots"]:
        n = node(root["id"])
        refs = sources(root["sources"])
        roots.add(n["id"])
        file, line = refs[0].rsplit(":", 1)
        n["startupRoot"] = True
        n.setdefault("entryPoints", []).append({"kind": "app", "title": "Старт приложения", "cls": root["condition"], "file": file, "line": int(line)})
    pairs = {}
    for i, edge in enumerate(data["edges"], 1):
        a, b = edge["from"], edge["to"]
        if a == b or edge["type"] not in TYPES or not edge["label"]:
            raise ValueError("startup.json: некорректный переход")
        refs = sources(edge["sources"])
        src, dst = node(a), node(b)
        if edge.get("stackRoot") is not None and (not isinstance(edge["stackRoot"], bool) or edge["type"] not in ("tab", "provide")):
            raise ValueError("startup.json: stackRoot допустим только для tab/provide")
        key = (a, b, edge["type"])
        if key in pairs:
            raise ValueError("startup.json: дублирующий переход " + str(key))
        pairs[key] = edge
        file, line = refs[0].rsplit(":", 1)
        existing = next((e for e in facts["edges"] if (e["from"], e["to"], e["type"]) == key and not e.get("popTo")), None)
        if existing and existing.get("evidence") in ("direct", "chain", "declared"):
            existing["startupPath"] = True
            if edge.get("stackRoot"):
                existing["stackRoot"] = True
            existing["label"] = edge["label"]
            existing["sites"] = list(dict.fromkeys((existing.get("sites") or []) + refs))
            if edge.get("cond"):
                existing["cond"] = edge["cond"]
        else:
            facts["edges"].append({"id": "startup:" + str(i), "from": a, "to": b, "type": edge["type"],
                "file": file, "line": int(line), "sites": refs, "label": edge["label"], "cond": edge.get("cond"),
                "provenance": "static", "evidence": "chain", "startupPath": True, "startupAdded": True,
                **({"stackRoot": True} if edge.get("stackRoot") else {})})
    seen = set(roots)
    while True:
        nxt = seen | {b for a,b,_ in pairs if a in seen}
        if nxt == seen: break
        seen = nxt
    if not roots or any(a not in seen for a,b,_ in pairs):
        raise ValueError("startup.json: есть маршрут без стартового экрана")
    for n in facts["nodes"]:
        if n.get("startupContext") and n["id"] not in seen:
            raise ValueError("startup.json: недостижимый контекст " + n["id"])
    # Optional on old maps, mandatory for new skill runs. A declared inventory
    # is not proof of completeness: retain its explicit review limitations.
    coverage = data.get("deeplinkCoverage")
    mechanism_ids = set()
    if coverage is not None:
        if not isinstance(coverage, dict) or not isinstance(coverage.get("mechanisms"), list):
            raise ValueError("startup.json: некорректный deeplinkCoverage")
        for mechanism in coverage["mechanisms"]:
            if not isinstance(mechanism, dict):
                raise ValueError("startup.json: некорректное описание механизма")
            mid = mechanism.get("id")
            if not isinstance(mid, str) or not mid.strip() or mid in mechanism_ids:
                raise ValueError("startup.json: повтор или неверный id механизма диплинков")
            mechanism_ids.add(mid)
            if mechanism.get("status") not in ("reviewed", "partial", "excluded"):
                raise ValueError("startup.json: неверный статус механизма диплинков")
            if not all(isinstance(mechanism.get(k), str) and mechanism[k].strip() for k in ("title", "condition")):
                raise ValueError("startup.json: механизму нужны название и условие")
            sources(mechanism["sources"])
            limits = mechanism.get("limitations", [])
            if not isinstance(limits, list) or any(not isinstance(x, str) or not x.strip() for x in limits):
                raise ValueError("startup.json: ограничения механизма должны быть списком строк")
            if mechanism["status"] != "reviewed" and not limits:
                raise ValueError("startup.json: объясни неполноту или исключение механизма")
        if not isinstance(coverage.get("limitations"), list) or any(not isinstance(x, str) or not x.strip() for x in coverage["limitations"]):
            raise ValueError("startup.json: укажи ограничения проверки диплинков")
        if not mechanism_ids and not coverage["limitations"]:
            raise ValueError("startup.json: объясни отсутствие механизмов диплинков")
    reviewed = {}
    for link in data.get("deeplinks", []):
        nid = link["id"]
        if nid not in local or (nid not in seen and not local[nid].get("inScope")):
            raise ValueError("startup.json: диплинк на экран вне подтверждённого пути " + nid)
        if not is_full_uri(link.get("uri")) or not isinstance(link.get("condition"), str) or not link["condition"].strip():
            raise ValueError("startup.json: диплинку нужен полный URI и условие")
        if coverage is not None:
            ids = link.get("mechanisms")
            if not isinstance(ids, list) or not ids or any(not isinstance(mid, str) or mid not in mechanism_ids for mid in ids):
                raise ValueError("startup.json: диплинк не связан с исследованным механизмом")
            if any(m["id"] in ids and m["status"] == "excluded" for m in coverage["mechanisms"]):
                raise ValueError("startup.json: диплинк связан с исключённым механизмом")
        optional = link.get("optionalParameters", [])
        if (not isinstance(optional, list)
                or any(not isinstance(name, str) or not re.search(r"(?:[?&])[^=&?#]+=" + re.escape("{" + name + "}") + r"(?:[&#]|$)", link["uri"]) for name in optional)):
            raise ValueError("startup.json: optionalParameters должны быть параметрами URI")
        refs = sources(link["sources"])
        file, line = refs[0].rsplit(":", 1)
        row = {k: copy.deepcopy(v) for k, v in link.items() if k != "id"}
        row.update(file=file, line=int(line))
        if any(r["uri"] == row["uri"] for r in reviewed.get(nid, [])):
            raise ValueError("startup.json: повтор URI для " + nid)
        reviewed.setdefault(nid, []).append(row)
    if coverage is not None:
        # The inventory is authoritative for public links. Do not silently keep
        # syntactically valid URI candidates from mechanisms not actually traced.
        for n in facts["nodes"]:
            if n.get("deeplinks"):
                n["deeplinkCandidates"] = n.pop("deeplinks")
    for nid, links in reviewed.items():
        n = local[nid]
        # Preserve the scanner's evidence, including route names, in the full JSON.
        n.setdefault("deeplinkCandidates", n.get("deeplinks", []))
        n["deeplinks"] = links
    for way in data["ways"]:
        sources(way["sources"])
    meta["startup"] = {k: copy.deepcopy(data[k]) for k in ("roots", "ways", "limitations")}
    if coverage is not None:
        meta["startup"]["deeplinkCoverage"] = copy.deepcopy(coverage)
    meta["startup"]["contextScreens"] = sum(bool(n.get("startupContext")) for n in facts["nodes"])
    meta["startup"]["pathEdges"] = len(pairs)
    return meta["startup"]
