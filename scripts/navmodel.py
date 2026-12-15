"""Модель навигации карты app-map (build.py, шаг 6).

Из сырых фактов scan.py получается дерево навигации от точек входа:
1. fold_parts — части одного экрана (шторки, фильтры, режимы, состояния) сворачиваются в экран-владелец;
2. attach_entries — старт приложения, входы из других фич и диплинки становятся свойствами экранов,
   служебные функции перехода — прямыми переходами между экранами;
3. build_tree — корни дерева: экраны старта приложения, затем экраны, которые открываются из другой фичи
   или по диплинку; у экрана один родитель, остальные переходы — связи; экраны без входа — под «Вход не найден»;
4. stack_model — куда ведёт «Назад» с учётом замены экрана, очистки стека и popUpTo (для панели экрана);
5. tree_layout — позиции полностью раскрытого дерева для стабильного порядка веток (HTML раскладывает дерево сам при раскрытии).
"""

import re
import math

SCREEN = ("screen", "dialog")
ROOT_KINDS = ("entry", "deeplink", "external", "unknown")
NAV_SKIP = ("back",)
MAX_ROWS = 8


def _index(facts):
    nodes = {n["id"]: n for n in facts["nodes"]}
    out, inc = {}, {}
    for e in facts["edges"]:
        if e["type"] in NAV_SKIP or e["from"] == e["to"]:
            continue
        out.setdefault(e["from"], []).append(e)
        inc.setdefault(e["to"], []).append(e)
    return nodes, out, inc


def _vm(n):
    v = n.get("vms") or []
    return v[0]["cls"] if v else None


# ---------- 1. Части экрана ----------

def part_candidates(facts):
    """Экраны, частью которых может оказаться экран: кто на него ведёт, у кого тот же ViewModel,
    а для экрана, на который нет переходов, — экраны из того же файла.
    Тот же список показывается модели в задании (поле partOf) и проверяется при сборке."""
    nodes, out, inc = _index(facts)
    scr = {nid: n for nid, n in nodes.items() if n["kind"] in SCREEN and n.get("inScope")}
    by_vm, by_file = {}, {}
    for nid, n in scr.items():
        if _vm(n):
            by_vm.setdefault((n.get("feature"), _vm(n)), []).append(nid)
        by_file.setdefault(n.get("file"), []).append(nid)
    res = {}
    for nid, n in scr.items():
        c = {e["from"] for e in inc.get(nid, []) if e["from"] in scr}
        if _vm(n):
            c |= set(by_vm[(n.get("feature"), _vm(n))])
        if not inc.get(nid):
            c |= set(by_file.get(n.get("file"), []))  # на экран нет переходов, а в его файле есть другой экран — похоже на встроенную часть
        c.discard(nid)
        if c:
            res[nid] = sorted(c)
    return res


def fold_parts(facts, part_of=None, problems=None):
    """Сворачивает части экрана в экран-владелец. Возвращает число свёрнутых узлов.

    Часть экрана — не отдельная точка навигации, а состояние или кусок другого экрана:
    - так ответила модель (partOf) — только из списка part_candidates;
    - диалог или шторка, которые открываются ровно с одного экрана и дальше никуда не ведут;
    - экран с тем же ViewModel, что и у другого экрана фичи, если на него нет переходов или это диалог.
    """
    nodes, out, inc = _index(facts)
    cands = part_candidates(facts)
    parent = {}
    for nid, p in sorted((part_of or {}).items()):
        if p in (cands.get(nid) or []):
            parent[nid] = (p, "модель: часть экрана")
        elif problems is not None:
            problems.append(f"screen:{nid}: partOf «{p}» нет в списке возможных экранов-владельцев, ответ отброшен")
    scr = {nid for nid, n in nodes.items() if n["kind"] in SCREEN and n.get("inScope")}
    for nid in sorted(scr):
        if nid in parent:
            continue
        n = nodes[nid]
        srcs = {e["from"] for e in inc.get(nid, []) if e["from"] in scr and e["from"] != nid}
        outs = {e["to"] for e in out.get(nid, []) if e["to"] != nid and nodes.get(e["to"], {}).get("kind") in SCREEN}
        own_in = [e for e in inc.get(nid, []) if e["from"] in scr]
        is_dialog = n["kind"] == "dialog" or (own_in and all(e["type"] == "dialog" for e in own_in))
        if is_dialog and len(srcs) == 1 and not (outs - srcs):
            p = next(iter(srcs))
            if not _vm(n) or _vm(n) == _vm(nodes[p]):
                parent[nid] = (p, "диалог или шторка внутри экрана")
                continue
        if _vm(n) and (is_dialog or not inc.get(nid)):
            same = [m for m in sorted(scr) if m != nid and m not in parent and _vm(nodes[m]) == _vm(n)
                    and nodes[m].get("feature") == n.get("feature") and (inc.get(m) or nodes[m]["kind"] != "dialog")]
            if same:
                parent[nid] = (same[0], "тот же ViewModel")

    def owner(nid, seen=()):
        p = parent.get(nid)
        if not p or nid in seen:
            return nid
        return owner(p[0], seen + (nid,))

    folded = 0
    for nid in sorted(parent):
        main = owner(nid)
        if main == nid:
            continue
        m, c = nodes[main], nodes[nid]
        opened = sorted({e.get("label") or "" for e in inc.get(nid, []) if owner(e["from"]) == main} - {""})
        m.setdefault("parts", []).append({
            "id": nid, "title": c.get("title") or c["cls"], "cls": c["cls"], "kind": c["kind"],
            "file": c.get("file") or "", "line": c.get("line") or 0, "reason": parent[nid][1],
            "desc": c.get("desc") or "", "openedBy": opened,
        })
        names = {e["name"] for e in m.get("events") or []}
        for e in c.get("events") or []:
            if e["name"] not in names:
                m.setdefault("events", []).append(dict(e, part=c.get("title") or c["cls"]))
                names.add(e["name"])
        eps = {e["endpoint"] for e in m.get("endpoints") or []}
        for e in c.get("endpoints") or []:
            if e["endpoint"] not in eps:
                m.setdefault("endpoints", []).append(e)
                eps.add(e["endpoint"])
        m["toggles"] = sorted(set(m.get("toggles") or []) | set(c.get("toggles") or []))
        vms = {v["cls"] for v in m.get("vms") or []}
        for v in c.get("vms") or []:
            if v["cls"] not in vms:
                m.setdefault("vms", []).append(v)
        folded += 1
    if not folded:
        return 0
    alias = {nid: owner(nid) for nid in parent}
    keep, seen = [], {}
    for e in facts["edges"]:
        e = dict(e, **{"from": alias.get(e["from"], e["from"]), "to": alias.get(e["to"], e["to"])})
        if e["from"] == e["to"]:
            continue
        if e.get("popTo") in alias:
            e["popTo"] = alias[e["popTo"]]
        key = (e["from"], e["to"], e["type"], e.get("popTo"), e.get("inclusive"))
        if key in seen:
            seen[key].setdefault("sites", []).extend(e.get("sites") or [])
            continue
        seen[key] = e
        keep.append(e)
    facts["edges"] = keep
    for u in facts.get("unresolved") or []:
        u["target"] = alias.get(u.get("target"), u.get("target"))
        u["candidates"] = sorted({alias.get(c, c) for c in u.get("candidates") or []})
    facts["nodes"] = [n for n in facts["nodes"] if n["id"] not in alias or alias[n["id"]] == n["id"]]
    return folded


# ---------- 2. Точки входа и диплинки — свойства экранов ----------

def attach_entries(facts):
    """Убирает с карты все узлы, кроме экранов.
    - диплинк → поле deeplinks экрана (показывается в панели экрана, не на графе);
    - старт приложения и вход из другой фичи → поле entryPoints экрана;
    - функция перехода, которую вызывают с экранов → прямой переход между экранами (via)."""
    nodes, out, inc = _index(facts)
    scr = {nid for nid, n in nodes.items() if n["kind"] in SCREEN}
    edges = [e for e in facts["edges"] if (e["from"] in scr and e["to"] in scr) or e["type"] in NAV_SKIP]
    keys = {(e["from"], e["to"], e["type"], e.get("popTo"), e.get("inclusive")) for e in edges}

    def reach(x, seen):
        res = []
        for e in out.get(x, []):
            t = e["to"]
            if t in scr:
                res.append((t, e))
            elif t in nodes and t not in seen:
                seen.add(t)
                res.extend(reach(t, seen))
        return res

    for n in facts["nodes"]:
        n.pop("entryPoints", None)
        n.pop("deeplinks", None)
    for x in sorted(nid for nid in nodes if nid not in scr):
        n = nodes[x]
        targets = reach(x, {x})
        preds = [e for e in inc.get(x, []) if e["from"] in scr]
        for e_in in preds:
            for j, (s, e_last) in enumerate(targets):
                ne = dict(e_in, to=s, id=f"{e_in.get('id') or 'E'}.{j + 1}")
                ne["via"] = (e_in["via"] + " → " if e_in.get("via") else "") + n["cls"]
                ne["cond"] = e_in.get("cond") or e_last.get("cond")
                if e_last.get("popTo") or e_last["type"] in ("clear", "replace"):
                    ne["type"] = e_last["type"]
                    for field in ("popTo", "inclusive"):
                        if field in e_last:
                            ne[field] = e_last[field]
                key = (ne["from"], s, ne["type"], ne.get("popTo"), ne.get("inclusive"))
                if key not in keys:
                    keys.add(key)
                    edges.append(ne)
        for s, e_last in targets:
            t = nodes[s]
            if n["kind"] == "deeplink":
                item = {"uri": n["cls"], "file": n.get("file") or "", "line": n.get("line") or 0}
                if item not in t.setdefault("deeplinks", []):
                    t["deeplinks"].append(item)
            elif not preds:
                kind = "feature" if x.startswith("api:") else "app"
                item = {"kind": kind, "title": ("Вход из другой фичи" if kind == "feature" else "Старт приложения"),
                        "cls": n["cls"], "file": n.get("file") or "", "line": n.get("line") or 0}
                if e_last.get("cond"):
                    item["cond"] = e_last["cond"]
                if item not in t.setdefault("entryPoints", []):
                    t["entryPoints"].append(item)
    facts["nodes"] = [n for n in facts["nodes"] if n["id"] in scr]
    facts["edges"] = edges
    for n in facts["nodes"]:
        if not n.get("entryPoints"):
            n.pop("entryPoints", None)
        if not n.get("deeplinks"):
            n.pop("deeplinks", None)
    return None


# ---------- 3. Дерево навигации от точек входа ----------

NO_ENTRY = "no_entry"
ROOT_TITLE = {"app": "Старт приложения", "feature": "Вход из другой фичи", "deeplink": "Только по диплинку",
              "unknown": "Вход не найден"}


def chain_heads(facts, ids=None):
    """Экраны, с которых начинаются цепочки: на них нельзя попасть ни с какого экрана, который не достижим из них же.
    В цикле без входа извне выбирается экран с наибольшим числом переходов (при равенстве — по имени)."""
    nodes, out, inc = _index(facts)
    if ids is None:
        ids = [nid for nid, n in nodes.items() if n["kind"] in SCREEN and n.get("inScope")]
    ids = sorted(ids)
    reach, reach_ok = {}, set(ids)
    for s0 in ids:
        seen, st = {s0}, [s0]
        while st:
            for e in out.get(st.pop(), []):
                if e["to"] in reach_ok and e["to"] not in seen:
                    seen.add(e["to"])
                    st.append(e["to"])
        reach[s0] = seen
    heads, covered = [], set()
    hint = re.compile(r"home|main|start|root|dashboard|launch|splash|welcome", re.I)
    for nid in sorted(ids, key=lambda x: (not hint.search(x), -len(out.get(x, [])), x)):
        if nid in covered:
            continue
        if all(nid not in reach[m] or m in reach[nid] for m in ids):
            heads.append(nid)
            covered |= {m for m in reach[nid] if nid in reach[m]}
    return sorted(heads, key=lambda x: (nodes[x].get("file") or "", x))


def _root_kind(n, from_other_feature=False):
    eps = n.get("entryPoints") or []
    if any(ep["kind"] == "app" for ep in eps):
        return "app"
    if from_other_feature or any(ep["kind"] == "feature" for ep in eps):
        return "feature"
    if n.get("deeplinks"):
        return "deeplink"
    return None


def build_tree(facts):
    """Дерево навигации от точек входа. Корни по порядку: экраны старта приложения, затем экраны,
    которые открываются из другой фичи, затем — только по диплинку (если до них не дойти от уже взятых корней).
    У каждого экрана: branch (id корня), parent, depth; переход от родителя к ребёнку помечается tree: true.
    Экраны без найденного входа собираются под узлом «Вход не найден»: его дети — начала их цепочек."""
    nodes, out, inc = _index(facts)
    # Догадки (переход приписан экрану только по внедрению зависимости) не становятся ветками дерева.
    out = {k: [e for e in v if e.get("evidence") != "di"] for k, v in out.items()}
    # Экраны вне scope (другие фичи) — не корни и не «Вход не найден»: если с них приходят в scope,
    # экран scope становится корнем «вход из другой фичи», а сами они видны в панели «Откуда приходят».
    scr = sorted((nid for nid, n in nodes.items() if n["kind"] in SCREEN and (n.get("inScope") or n.get("startupContext"))),
                 key=lambda x: (nodes[x].get("file") or "", nodes[x].get("line") or 0, x))
    ext_in = {e["to"] for e in facts["edges"] if e["type"] not in NAV_SKIP
              and nodes.get(e["from"], {}).get("kind") in SCREEN and not nodes[e["from"]].get("inScope")}
    owner, roots = {}, []

    def spread(start, rid, allowed=None):
        frontier = [start]
        while frontier:
            nxt = []
            for c in frontier:
                if not (nodes[c].get("inScope") or nodes[c].get("startupContext")):
                    continue  # экран другой фичи — лист: её переходы рисуются в её карте
                for e in sorted(out.get(c, []), key=lambda e: (not e.get("startupPath"), e.get("line") or 0, e["to"])):
                    if nodes[c].get("startupContext") and not e.get("startupPath"):
                        continue
                    t = e["to"]
                    if t in owner or nodes.get(t, {}).get("kind") not in SCREEN or (allowed is not None and t not in allowed):
                        continue
                    owner[t] = (rid, c, owner[c][2] + 1)
                    nxt.append(t)
            frontier = nxt

    def reach_size(start):
        seen, st = {start}, [start]
        while st:
            for e in out.get(st.pop(), []):
                if e["to"] not in seen and nodes.get(e["to"], {}).get("inScope"):
                    seen.add(e["to"])
                    st.append(e["to"])
        return len(seen)

    for kind in ("app", "feature", "deeplink"):
        # Сначала входы, от которых достижимо больше экранов: вход, до которого можно дойти от другого входа того же вида,
        # становится веткой, а не отдельным корнем.
        cands = [nid for nid in scr if _root_kind(nodes[nid], nid in ext_in) == kind]
        for nid in sorted(cands, key=lambda x: -reach_size(x)):
            if nid not in owner:
                roots.append({"id": nid, "kind": kind})
                owner[nid] = (nid, None, 0)
                spread(nid, nid)
    left = set(nid for nid in scr if nid not in owner)
    if left:
        facts["nodes"].append({
            "id": NO_ENTRY, "kind": "unknown", "cls": "откуда открываются, не найдено", "fq": "",
            "title": "Вход не найден", "titleBy": "auto", "module": "", "feature": "", "file": "", "line": 0,
            "inScope": True, "events": [], "endpoints": [], "toggles": [], "vms": [], "root": True,
        })
        owner[NO_ENTRY] = (NO_ENTRY, None, 0)
        roots.append({"id": NO_ENTRY, "kind": "unknown"})
        while left:
            for h in chain_heads(facts, left):
                if h in left:
                    owner[h] = (NO_ENTRY, NO_ENTRY, 1)
                    left.discard(h)
                    spread(h, NO_ENTRY, left)
                    left -= set(owner)
    by_id = {n["id"]: n for n in facts["nodes"]}
    for nid, (rid, parent, depth) in owner.items():
        n = by_id[nid]
        n["branch"], n["parent"], n["depth"] = rid, parent, depth
    for i, r in enumerate(roots):
        n = by_id[r["id"]]
        n["branchRoot"] = True
        n["rootKind"] = r["kind"]
        r["order"] = i
        r["title"] = n.get("title") or n["cls"]
        r["screens"] = sum(1 for nid, v in owner.items() if v[0] == r["id"] and nid != NO_ENTRY)
    marked = set()
    for e in facts["edges"]:
        o = owner.get(e["to"])
        e.pop("tree", None)
        if o and o[1] == e["from"] and e["to"] not in marked and e["type"] not in NAV_SKIP and e.get("evidence") != "di":
            e["tree"] = True
            marked.add(e["to"])
    facts["meta"]["roots"] = roots
    facts["meta"]["noEntry"] = sum(1 for nid, v in owner.items() if v[0] == NO_ENTRY and nid != NO_ENTRY)
    return roots


# ---------- 4. Стек и «Назад» ----------

def stack_model(facts):
    """Возможные возвраты по подтверждённым переходам, а не по дереву раскладки.

    clear без popTo заменяет весь стек. clear с popTo=stackRoot сохраняет
    корень текущего стека. stackRoot на входе в независимую вкладку задаёт
    корень вложенного стека, но не утверждает, куда ведёт Назад из него.
    Неизвестный корень не считается выходом. Множества вычисляются до
    неподвижной точки: циклы и несколько входов не зависят от порядка обхода.
    """
    nodes = {n["id"]: n for n in facts["nodes"]}
    allowed = {"direct", "chain", "declared"}
    edges = [e for e in facts["edges"] if e["type"] not in NAV_SKIP
             and e["from"] != e["to"] and e.get("evidence") in allowed
             and e["from"] in nodes and e["to"] in nodes]
    # Don't leak outdated values when the same facts are recomputed.
    for e in facts["edges"]:
        e.pop("backTo", None)
    roots = {nid: set() for nid in nodes}
    backs = {nid: set() for nid in nodes}
    incoming = {e["to"] for e in edges}
    starts = {nid for nid,n in nodes.items()
              if n.get("startupRoot") or any(ep["kind"] == "app" for ep in n.get("entryPoints") or [])}
    for nid, n in nodes.items():
        eps = n.get("entryPoints") or []
        if nid in starts:
            roots[nid].add(nid)
            backs[nid].add("exit")
        if any(ep["kind"] == "feature" for ep in eps):
            roots[nid].add("?")
            backs[nid].add("other")
        if not roots[nid] and nid not in incoming:
            roots[nid].add("?")
            backs[nid].add("other" if not n.get("inScope") and not n.get("startupContext") else "?")

    def pop_targets(e):
        pop = e.get("popTo")
        if pop == "stackRoot":
            return roots[e["from"]]
        if pop == "start":
            return roots[e["from"]] or {"?"}
        return {pop} if pop in nodes else {"?"}

    def result_roots(e):
        src, dst, t = e["from"], e["to"], e["type"]
        if e.get("stackRoot") or (t == "clear" and not e.get("popTo")) or e.get("popTo") == "graph":
            return {dst}
        if t in ("tab", "provide"):
            # Switching content is not proof that it has a separate stack.
            return {"?"}
        if t == "replace":
            return {dst if r == src else r for r in roots[src]}
        if e.get("popTo") and e.get("inclusive"):
            targets = pop_targets(e)
            return {dst if r in targets else r for r in roots[src]}
        return roots[src]

    def result_backs(e):
        src, dst, t = e["from"], e["to"], e["type"]
        pop = e.get("popTo")
        if e.get("stackRoot"):
            return {"?"}
        if pop:
            if pop == "graph":
                return {"exit"}
            targets = pop_targets(e)
            if e.get("inclusive"):
                return set().union(*(backs.get(p, {"?"}) for p in targets))
            return set(targets)
        if t == "clear":
            return {"exit"}
        if t in ("replace", "tab", "provide"):
            return backs[src]
        return {src}

    changed = True
    while changed:
        changed = False
        for e in edges:
            dst = e["to"]
            r, b = result_roots(e) - roots[dst], result_backs(e) - backs[dst]
            if r or b:
                roots[dst].update(r)
                backs[dst].update(b)
                changed = True

    for e in edges:
        b = result_backs(e) or {"?"}
        if e.get("popTo") and e["popTo"] != "stackRoot":
            if b == {"exit"}:
                e["type"] = "clear"
            elif e["popTo"] == e["from"] and e.get("inclusive"):
                e["type"] = "replace"
        if e.get("popTo") or e["type"] in ("replace", "clear"):
            e["backTo"] = sorted(b)
    for n in facts["nodes"]:
        if n["kind"] in SCREEN and n.get("inScope"):
            n["back"] = sorted(backs[n["id"]] or {"?"})
    facts.pop("returns", None)


# ---------- 5. Раскладка раскрытого дерева ----------

def tree_layout(facts):
    """Позиции полностью раскрытого дерева: колонка — глубина, строка — порядок листьев; корни друг под другом."""
    nodes = {n["id"]: n for n in facts["nodes"]}
    kids = {}
    for e in facts["edges"]:
        if e.get("tree"):
            kids.setdefault(e["from"], []).append(e["to"])
    for n in facts["nodes"]:
        if n.get("parent") == NO_ENTRY:
            kids.setdefault(NO_ENTRY, []).append(n["id"])
    roots = [r["id"] for r in facts["meta"].get("roots") or [] if r["id"] in nodes]
    row = [0]

    def place(nid, depth, seen):
        seen.add(nid)
        ch = [c for c in dict.fromkeys(kids.get(nid, [])) if c not in seen]
        nodes[nid]["c"] = depth
        if not ch:
            nodes[nid]["r"] = row[0]
            row[0] += 1
            return
        for c in ch:
            place(c, depth + 1, seen)
        nodes[nid]["r"] = (nodes[ch[0]]["r"] + nodes[ch[-1]]["r"]) / 2

    seen = set()
    for r in roots:
        place(r, 0, seen)
        row[0] += 1
    for n in facts["nodes"]:
        if "c" not in n:
            n["c"], n["r"] = 0, row[0]
            row[0] += 1
    facts["groups"] = []
    return max((n["c"] for n in facts["nodes"]), default=0) + 1
