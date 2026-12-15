"""Separate DI endpoint candidates from screen-attributed call chains.

A review is source-based, not a runtime network trace. Raw scanner facts remain unchanged.
"""
import json
from pathlib import Path

PHASES = {"init", "action", "before", "background"}
STATUSES = {"network", "cached", "earlier", "excluded"}
def apply(facts, directory):
    path = Path(directory) / "requests.review.json"
    review = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in ("branch", "commit", "factsHash"):
            if data.get(key) != facts["meta"].get(key):
                raise ValueError("requests.review.json: устаревшее поле " + key)
        review = data["screens"]
    nodes = {n["id"]: n for n in facts["nodes"] if n["kind"] in ("screen", "dialog")}
    if set(review) - set(nodes):
        raise ValueError("requests.review.json: неизвестные экраны " + str(sorted(set(review) - set(nodes))))
    def validate_sources(refs):
        if not isinstance(refs, list) or not refs:
            raise ValueError("requests.review.json: нужны источники")
        for ref in refs:
            file, sep, line = ref.rpartition(":")
            p = Path(file)
            if not sep or not line.isdigit() or int(line) < 1 or p.is_absolute() or ".." in p.parts or not p.is_file():
                raise ValueError("requests.review.json: неверный источник " + ref)
            with p.open(encoding="utf-8") as fh:
                if not any(i == int(line) for i, _ in enumerate(fh, 1)):
                    raise ValueError("requests.review.json: строка вне файла " + ref)
    stats = dict(reviewedScreens=0, network=0, cached=0, earlier=0, excluded=0, candidates=0)
    for nid, n in nodes.items():
        raw = n.get("endpoints") or []
        candidates = {e["endpoint"]: e for e in raw}
        n["endpointCandidates"] = []
        n["endpoints"] = []
        n["requestData"] = []
        n["requestReview"] = "partial" if nid in review else "unreviewed"
        seen = set()
        for item in review.get(nid, []):
            endpoint, status = item["endpoint"], item["status"]
            if not isinstance(endpoint, str) or not endpoint.strip() or status not in STATUSES:
                raise ValueError("requests.review.json: неверный endpoint/status")
            if endpoint in seen:
                raise ValueError("requests.review.json: дублирующий endpoint " + endpoint)
            seen.add(endpoint)
            if not item.get("condition") or not item.get("chain"):
                raise ValueError("requests.review.json: нужны условие и цепочка")
            validate_sources(item["sources"])
            if status in ("network", "cached", "earlier") and item.get("phase") not in PHASES:
                raise ValueError("requests.review.json: неверный этап")
            if status == "earlier" and (item["phase"] != "before" or not item.get("origin")):
                raise ValueError("requests.review.json: для предзагрузки нужны этап before и источник")
            if status == "network" and item["phase"] == "before":
                raise ValueError("requests.review.json: предзагрузка не запрос текущего экрана")
            candidate = candidates.get(endpoint, {})
            row = dict(candidate, **item)
            if not candidate:
                file, line = item["sources"][-1].rsplit(":",1)
                row.setdefault("file",file)
                row.setdefault("line",int(line))
                row.setdefault("service","")
                row.setdefault("fn",None)
            if status == "network":
                n["endpoints"].append(row)
            else:
                n["requestData"].append(row)
            if n.get("inScope"):
                stats[status] += 1
        n["endpointCandidates"] = [e for e in raw if e["endpoint"] not in seen]
        if n.get("inScope"):
            stats["reviewedScreens"] += int(nid in review)
            stats["candidates"] += len(n["endpointCandidates"])
    facts["meta"]["requestReview"] = stats
    return stats
