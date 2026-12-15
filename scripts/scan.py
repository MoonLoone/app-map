#!/usr/bin/env python3
"""Шаг скилла app-map: детерминированный сбор фактов из кода мобильного приложения (Android, iOS).

Запуск из корня репозитория:
    python3 .gigacode/skills/app-map/scripts/scan.py --list-features
    python3 .gigacode/skills/app-map/scripts/scan.py --scope <путь фичи>
    python3 .gigacode/skills/app-map/scripts/scan.py --scope all

Правила поиска берутся из профиля проекта (см. profile_tool.py).
Результат: build/app-map/<имя>/facts.json и краткая сводка в консоли. Модель на этом шаге не нужна.
"""

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lang import Index, balanced  # noqa: E402
import profiles  # noqa: E402
import util  # noqa: E402
import history  # noqa: E402

DECL_BEFORE = re.compile(r"\b(class|fun|object|interface|typealias|struct|enum|extension|protocol|func|actor|is|as)\s+$")
FACTORY = r"(?:\.\s*(?:newInstance|create|instance|make|instantiate|start|newIntent|createIntent|launch|build)\w*\s*)?"
GENERIC_CTOR = re.compile(r"(?<![\w.])([A-Z]\w*)\s*\(")
SCREEN_NAME = {"android": re.compile(r"(Screen|Fragment|Activity|Page|Dialog|BottomSheet|Sheet)$"),
               "ios": re.compile(r"(Screen|ViewController|Page|Scene)$")}
DATAISH = re.compile(r"(State|Params?|Events?|Config|Data|Models?|Effects?|Holder|Entry|EntryPoint|Point|Args|Result|Action|Intent|Item|Ui|UI|Dto|DTO|Owned|Factory|Provider|Builder|Callback|Listener|Handler|Delegate|Content|Contract|Component)$")


def scope_prefixes(scopes):
    if not scopes or scopes == ["all"]:
        return None
    return [s.strip("/") + "/" for s in scopes]


def in_scope(f, prefixes):
    if prefixes is None:
        return True
    return any((f.rel + "/").startswith(s) or (f.module + "/").startswith(s) or (f.feature + "/").startswith(s) for s in prefixes)


def screenish_classes(index, platform, prefixes, prof=None):
    """Конкретные классы в scope, которые по имени похожи на экраны (знаменатель покрытия)."""
    rx = SCREEN_NAME[platform]
    exname = (prof or {}).get("screens", {}).get("exclude_name_regex") or r"^(?:Base|Abstract)[A-Z]|Previews?$"
    exname = re.compile(exname)
    out = []
    for lst in index.classes.values():
        for c in lst:
            if c.abstract or c.kind not in ("class", "struct") or not rx.search(c.name) or exname.search(c.name):
                continue
            if in_scope(c.file, prefixes):
                out.append(c)
    return out
METRIC_OBJ_RE = re.compile(r"\b(?:data\s+)?(?:object|class)\s+(\w+)\s*(?:\([^)]*\))?\s*:\s*(\w+)\s*\(\s*\)\s*\{")
METRIC_NAME_RE = re.compile(r"\bname\s*(?::\s*String)?\s*=\s*\"((?:[^\"\\]|\\.)+)\"")
EVENT_ENUM_RE = re.compile(r"(?i)event|metric|analytic|track")


def rel(path, root):
    return util.relpath(path, root)


def git_info(root):
    def run(*args):
        try:
            return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    return {"commit": run("rev-parse", "--short", "HEAD"), "branch": run("rev-parse", "--abbrev-ref", "HEAD")}


def app_version(root, prof):
    for item in prof.get("version") or []:
        for path in sorted(glob.glob(os.path.join(root, item["file"]))):
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    m = re.search(item["regex"], fh.read(), re.M)
            except OSError:
                continue
            if m:
                return m.group(1).strip()
    return ""


def wrap(rx):
    return r"(?<![\w])(?:" + rx + r")(?![\w])"


def norm_route(s):
    s = s.split("?")[0]
    segs = [x for x in s.split("/") if x and not x.startswith("{") and "$" not in x]
    return "/".join(segs)


def looks_like_event(v):
    if not v or len(v) > 90 or len(v) < 3:
        return False
    if "/" in v or v.startswith("http") or "\n" in v:
        return False
    return bool(re.match(r"^[A-Za-zЀ-ӿ{][\wЀ-ӿ {}.:\-]*$", v))


def build_index(root, prof):
    src = prof.get("sources") or {}
    return Index(root, prof["languages"], prof.get("modules") or {},
                 skip_dirs=src.get("skip_dirs"), skip_parts=src.get("skip_parts"))


class Scanner:
    def __init__(self, root, prof, include_debug=False, index=None, quiet=False):
        self.root = root
        self.P = prof
        self.quiet = quiet
        self.log("Индексирую исходники...")
        self.ix = index or build_index(root, prof)
        self.log(f"  файлов: {len(self.ix.files)}, классов: {sum(len(v) for v in self.ix.classes.values())}")
        self.include_debug = include_debug
        self.nodes = {}
        self.edges = []
        self.unresolved = []
        self.vm_to_screens = {}
        self.class_owner_cache = {}
        self._all_families = None
        self.metric_names = {}
        self.enum_values = {}
        self.facades = {}
        self.toggle_props = {}
        self.endpoints_by_class = {}
        self.screen_cands = {}
        self.screen_by_name = {}
        self.constructed_in = None
        nav = prof.get("navigation") or {}
        self.markers = [(re.compile(wrap(rx)), t) for rx, t in dict((rx, t) for rx, t in nav.get("markers") or []).items()]
        self._marker_regions_cache = {}
        self.after_window = int(nav.get("after_window") or 0)
        self.require_marker = bool(nav.get("require_marker"))
        self.mode = nav.get("mode") or "window"
        ent = prof.get("entries") or {}
        self.ent = ent
        self.dl_class_rx = re.compile(ent["deeplink_class_regex"]) if ent.get("deeplink_class_regex") else None
        self.dl_branch_rx = re.compile(ent["deeplink_branch_regex"]) if ent.get("deeplink_branch_regex") else None
        an = prof.get("analytics") or {}
        self.send_rx = [re.compile(x) for x in an.get("send_regex") or []]
        self.name_arg_rx = [re.compile(x) for x in an.get("name_arg_regex") or []]
        tg = prof.get("toggles") or {}
        self.toggle_call_rx = [re.compile(x) for x in tg.get("call_regex") or []]
        self.toggle_delegate = tg.get("delegate")
        self.core_prefixes = tuple((prof.get("modules") or {}).get("core_prefixes") or [])
        self.preview_ranges = {}
        for c in self.all_classes():
            c.node_id = None
        for f in self.ix.files.values():
            f._metric_families = None
            for c in f.classes:
                c.node_id = None

    def log(self, msg):
        if not self.quiet:
            print(msg, flush=True)

    # ---------- экраны ----------

    def all_classes(self):
        for lst in self.ix.classes.values():
            for c in lst:
                yield c

    def find_screens(self):
        sp = self.P.get("screens") or {}
        base = sp.get("base_classes") or {}
        excl = set(sp.get("exclude_base_classes") or [])
        exname = re.compile(sp["exclude_name_regex"]) if sp.get("exclude_name_regex") else None
        nc = sp.get("name_conforms") or {}
        nc_rx = re.compile(nc["name_regex"]) if nc.get("name_regex") else None
        nc_conf = set(nc.get("conforms") or [])
        for c in self.all_classes():
            if c.abstract or c.kind not in ("class", "struct"):
                continue
            if exname and exname.search(c.name):
                continue
            anc = self.ix.ancestors(c)
            kind, best = None, None
            for root_name, k in base.items():
                if root_name in anc:
                    i = anc.index(root_name)
                    if best is None or i < best:
                        kind, best = k, i
            if not kind and nc_rx and nc_conf & set(anc) and nc_rx.search(c.name):
                kind = nc.get("kind") or "screen"
            if not kind:
                continue
            if excl & set(anc) and not self.include_debug:
                continue
            self.screen_cands[id(c)] = (c, kind)

    def discover_nav_targets(self):
        """Режим contain (SwiftUI): экран — это View, которую открывают навигацией."""
        conf = set((self.P.get("screens") or {}).get("nav_target_conforms") or [])
        if not conf:
            return
        sp = self.P.get("screens") or {}
        exname = re.compile(sp["exclude_name_regex"]) if sp.get("exclude_name_regex") else None
        cands = {}
        for c in self.all_classes():
            if c.kind in ("class", "struct") and not c.abstract and conf & set(self.ix.ancestors(c)):
                if exname and exname.search(c.name):
                    continue
                cands.setdefault(c.name, []).append(c)
        for f in self.ix.files.values():
            for m, t in self.innermost_regions(f, GENERIC_CTOR):
                if t == "none" or self.in_preview(f, m.start()):
                    continue
                for c in cands.get(m.group(1), []):
                    if id(c) not in self.screen_cands:
                        self.screen_cands[id(c)] = (c, "dialog" if t == "dialog" else "screen")
                    elif t != "dialog" and self.screen_cands[id(c)][1] == "dialog":
                        self.screen_cands[id(c)] = (c, "screen")

    def materialize_screens(self):
        names = {}
        for c, kind in self.screen_cands.values():
            names.setdefault(c.name, []).append((c, kind))
        for name, lst in names.items():
            for c, kind in lst:
                nid = name if len(lst) == 1 else f"{name}@{c.file.module}"
                self.nodes[nid] = self.new_node(nid, kind, c.name, c.fq, c.file, c.line)
                c.node_id = nid
                self.screen_by_name.setdefault(name, []).append(c)
        self.log(f"  экранов и диалогов: {len(self.nodes)}")

    def new_node(self, nid, kind, cls, fq, f, line, **extra):
        return {"id": nid, "kind": kind, "cls": cls, "fq": fq, "module": f.module, "feature": f.feature,
                "file": f.rel, "line": line, "vms": [], "events": [], "toggles": [], "endpoints": [],
                "title": None, "desc": None, **extra}

    def make_node(self, nid, kind, cls, f, line, **extra):
        if nid not in self.nodes:
            self.nodes[nid] = self.new_node(nid, kind, cls, cls, f, line, **extra)
        return nid

    def node_for_class(self, c):
        return getattr(c, "node_id", None)

    def screen_span(self, n, f):
        """Часть файла, относящаяся к экрану: тело функции-экрана, тело класса (если в файле несколько экранов) или весь файл."""
        nid = n["id"]
        if nid in self.node_spans:
            return self.node_spans[nid]
        if n["kind"] in ("screen", "dialog"):
            same = [x for x in self.nodes.values() if x["file"] == f.rel and x["kind"] in ("screen", "dialog")]
            if len(same) > 1:
                c = next((c for c in f.classes if c.name == n["cls"]), None)
                if c is not None:
                    return (c.pos, c.body_end if c.body_start is not None else c.header_end)
        return None

    def link_viewmodels(self):
        pats = [re.compile(x) for x in (self.P.get("viewmodel") or {}).get("patterns") or []]
        for nid, n in self.nodes.items():
            f = self.ix.files.get(n["file"])
            if f is None:
                continue
            span = self.screen_span(n, f)
            text = f.code[span[0]:span[1]] if span else f.code
            names = set()
            for rx in pats:
                names.update(x for x in rx.findall(text) if isinstance(x, str))
            for vm in sorted(names):
                c = self.ix.resolve(vm, f)
                if c is None or self.node_for_class(c):
                    continue
                if any(v["cls"] == c.name for v in n["vms"]):
                    continue
                n["vms"].append({"cls": c.name, "file": c.file.rel, "line": c.line})
                self.vm_to_screens.setdefault(id(c), set()).add(nid)

    # ---------- владельцы мест вызова ----------

    def build_injection_index(self):
        self.injected_into = {}
        for c in self.all_classes():
            for _, t in c.params:
                self.injected_into.setdefault(t, []).append(c)
                for impl in self.ix.implementers.get(t, []):
                    if impl.name != t:
                        self.injected_into.setdefault(impl.name, []).append(c)

    def build_construction_index(self):
        self.constructed_in = {}
        for f in self.ix.files.values():
            for m in GENERIC_CTOR.finditer(f.code):
                c = self.class_at(f, m.start())
                if c is not None and c.name != m.group(1):
                    self.constructed_in.setdefault(m.group(1), set()).add(c)

    def owners_of_class(self, c, depth=0):
        """Экраны, к которым относится код класса: сам экран, его ViewModel, класс, внедрённый в них, или компонент экрана."""
        key = id(c)
        if key in self.class_owner_cache:
            return self.class_owner_cache[key]
        self.class_owner_cache[key] = set()
        res = set()
        nid = self.node_for_class(c)
        if nid:
            res.add(nid)
        res |= self.vm_to_screens.get(key, set())
        if not res and depth < 3:
            for sub in self.ix.implementers.get(c.name, []):
                if sub.file.module == c.file.module and sub is not c:
                    res |= self.owners_of_class(sub, depth + 1)
        if not res and depth < 2:
            for user in self.injected_into.get(c.name, []):
                if user.file.module != c.file.module:
                    continue
                res |= self.owners_of_class(user, depth + 1)
        if not res and depth < 3 and self.constructed_in is not None:
            for user in self.constructed_in.get(c.name, ()):
                res |= self.owners_of_class(user, depth + 1)
            if len(res) > 8:
                res = set()
        self.class_owner_cache[key] = res
        return res

    def class_at(self, f, pos):
        best = None
        for c in f.classes:
            if c.body_start is not None and c.body_start <= pos < c.body_end:
                if best is None or c.body_start > best.body_start:
                    best = c
        if best is not None and best.kind == "extension" and best.primary is not None:
            return best.primary
        return best

    def is_app_class(self, c, f):
        e = self.ent
        if f.module in (e.get("app_modules") or []):
            return True
        if c.name.endswith(tuple(e.get("app_class_suffixes") or ())) and e.get("app_class_suffixes"):
            return True
        conf = set(e.get("app_conforms") or [])
        return bool(conf and conf & set(self.ix.ancestors(c)))

    def owner_at(self, f, pos, line, strict=False):
        """Возвращает (список id узлов-источников, описание) для места вызова.
        strict — без догадок по внедрению зависимостей: только сам экран, его ViewModel и точки входа."""
        c = self.class_at(f, pos)
        if c is None:
            return [], "top-level"
        fa = self.ent.get("feature_api")
        if fa and c.name.endswith(fa.get("class_suffix") or "") and any(p.endswith(tuple(fa.get("parent_suffixes") or ())) for p in c.parents):
            api = next(p for p in c.parents if p.endswith(tuple(fa["parent_suffixes"])))
            kind, member, _ = self.ix.enclosing_member(f, line)
            if member:
                nid = f"api:{api}.{member}"
                self.make_node(nid, "entry", f"{api}.{member}", f, line, api=api, member=member, memberKind=kind)
                return [nid], "feature-api"
        dl_class = set(self.ent.get("deeplink_parents") or []) & set(c.parents) or (self.dl_class_rx and self.dl_class_rx.search(c.name))
        if dl_class and self.dl_branch_rx:
            route = None
            for m in self.dl_branch_rx.finditer(f.code[c.body_start:pos]):
                route = next((g for g in m.groups() if g), None) if m.groups() else m.group(0)
            if route:
                return [self.make_node(f"dl:{route}", "deeplink", route, f, line)], "deeplink"
        owners = self.direct_owners(c) if strict else self.owners_of_class(c)
        if not owners and not strict:
            return self.entry_fallback(c, f, line)
        return sorted(owners), c.name

    def entry_fallback(self, c, f, line):
        """Код без экрана: класс диплинков или класс приложения (Application, Activity запуска, SceneDelegate) —
        точка входа; иначе источника нет."""
        _, member, _ = self.ix.enclosing_member(f, line)
        member = member or "init"
        if self.dl_class_rx and self.dl_class_rx.search(c.name):
            return [self.make_node(f"dl:{c.name}.{member}", "deeplink", f"{c.name}.{member}", f, line)], "deeplink"
        if self.is_app_class(c, f):
            return [self.make_node(f"app:{c.name}.{member}", "entry", f"{c.name}.{member}", f, line)], "app"
        return [], c.name

    def direct_owners(self, c):
        """Экраны, к которым класс относится без догадок: сам экран или его ViewModel."""
        nid = self.node_for_class(c)
        return {nid} if nid else set(self.vm_to_screens.get(id(c), set()))

    # ---------- цепочки вызовов ----------
    # Идея из Understand Anything: связь подтверждается найденным вызовом, а не соседством в коде или внедрением
    # зависимости. Если переход открывает не экран и не его ViewModel (роутер, API фичи, блок на чужом экране),
    # ищем, кто вызывает метод с этим переходом: по имени метода и типу получателя (параметр конструктора,
    # свойство, локальная переменная). Поднимаемся, пока не дойдём до экрана, его ViewModel или точки входа.

    CALL_RX = re.compile(r"(?<![\w$])(\w+)\s*(?:\?|!!)?\.\s*([a-zA-Z_]\w*)\s*(?:\(|\{)|(?<![\w$])(\w+)\s*::\s*([a-zA-Z_]\w*)\b")
    TOGGLE_TYPE_RX = re.compile(r"Toggle|FeatureFlag|Flags?$|Rubilnik|FeatureConfig|RemoteConfig")
    MAX_CHAIN = 6

    def call_sites(self):
        """Все вызовы вида recv.method( / recv::method по всем файлам: {method: [(файл, позиция, получатель)]}."""
        if getattr(self, "_call_sites", None) is None:
            idx = {}
            for f in self.ix.files.values():
                for m in self.CALL_RX.finditer(f.code):
                    recv, meth = (m.group(1), m.group(2)) if m.group(2) else (m.group(3), m.group(4))
                    idx.setdefault(meth, []).append((f, m.start(), recv))
            self._call_sites = idx
        return self._call_sites

    def var_type(self, f, c, name, pos):
        """Тип переменной name в месте pos: параметр конструктора класса, свойство, локальная переменная.
        Возвращает простое имя типа или None."""
        if c is not None:
            for pn, pt in c.params:
                if pn == name:
                    return re.sub(r"<.*", "", pt).split(".")[-1]
        cache = self.__dict__.setdefault("_var_decls", {})
        key = (f.rel, name)
        if key not in cache:
            cache[key] = self._var_decls_in(f, name)
        best = None
        for p0, t in cache[key]:
            if p0 > pos and best is not None:
                break
            best = t
        return best

    def _var_decls_in(self, f, name):
        """Объявления переменной name в файле: [(позиция, простое имя типа)]."""
        if not re.search(r"\b" + re.escape(name) + r"\b", f.code):
            return []
        rx = re.compile(r"\b(?:val|var|let)\s+" + re.escape(name) + r"\b\s*(?::\s*([\w.]+)[?!]?)?\s*(?:by\s+\w+\s*)?"
                        r"(?:=\s*(?:(?:hiltViewModel|viewModel|koinViewModel|activityViewModels|viewModels|get|inject)\s*<\s*([\w.]+)\s*>"
                        r"|([A-Z][\w.]*)\s*[({]))?")
        out = []
        for m in rx.finditer(f.code):
            t = m.group(1) or m.group(2) or m.group(3)
            if t:
                out.append((m.start(), t.split(".")[-1]))
        return out

    def receiver_matches(self, f, caller_cls, recv, pos, target):
        """Получатель вызова recv имеет тип target (или его родителя). Если тип не определить — совпадение по имени:
        имя переменной — окончание имени класса или его интерфейса (historyEntryPoint → MainScreenHistoryEntryPoint)."""
        names = {target.name} | set(self.ix.ancestors(target))
        if recv in ("this", "self"):
            return caller_cls is target
        if recv in ("it", "super") or not recv[:1].isalpha():
            return False
        t = self.var_type(f, caller_cls, recv, pos)
        if t:
            return t in names, "type"
        low = recv.lower()
        if len(low) >= 6 and any(n.lower().endswith(low) for n in names):
            return True, "name"
        return False

    def callers(self, c, member):
        """Места вызова метода member класса c: снаружи — через получатель нужного типа, внутри класса — по имени."""
        key = (c.fq, member)
        cache = self.__dict__.setdefault("_callers_cache", {})
        if key in cache:
            return cache[key]
        res = []
        for f, pos, recv in self.call_sites().get(member, ()):
            caller = self.class_at(f, pos)
            ok = self.receiver_matches(f, caller, recv, pos, c)
            if isinstance(ok, tuple):
                ok, how = ok
            else:
                how = "type"
            if ok:
                res.append((f, pos, how))
        if c.body_start is not None:
            body = c.file.code[c.body_start:c.body_end]
            for m in re.finditer(r"(?<![\w.:$])" + re.escape(member) + r"\s*\(", body):
                before = body[max(0, m.start() - 12):m.start()]
                if re.search(r"\b(fun|func|def|void)\s+$", before):
                    continue
                res.append((c.file, c.body_start + m.start(), "self"))
        cache[key] = res
        return res

    def chain_owners(self, f, pos, line, depth=0, seen=None):
        """[(id узла-источника, цепочка шагов)] — кто на самом деле вызывает переход в этом месте."""
        seen = set() if seen is None else seen
        owners, _ = self.owner_at(f, pos, line, strict=True)
        if owners:
            return [(o, []) for o in owners]
        c = self.class_at(f, pos)
        if c is None or depth >= self.MAX_CHAIN:
            return []
        _, member, _ = self.ix.enclosing_member(f, line)
        if not member or (c.fq, member) in seen:
            return []
        seen.add((c.fq, member))
        res = []
        for g, p, how in self.callers(c, member):
            gl = g.line_of(p)
            step = f"{c.name}.{member}" + (" (по имени переменной)" if how == "name" else "")
            sub = self.chain_owners(g, p, gl, depth + 1, seen)
            if not sub:
                gc = self.class_at(g, p)
                if gc is not None and not self.callers_exist(gc, g, gl):
                    sub = [(o, []) for o in self.entry_fallback(gc, g, gl)[0]]
            for o, ch in sub:
                res.append((o, [step] + ch))
        return res

    def callers_exist(self, c, f, line):
        _, member, _ = self.ix.enclosing_member(f, line)
        return bool(member and self.callers(c, member))

    # ---------- переходы по конструкторам экранов ----------

    def in_preview(self, f, pos):
        if f.lang != "swift":
            return False
        rng = self.preview_ranges.get(f.rel)
        if rng is None:
            rng = []
            for m in re.finditer(r"#Preview\b[^{\n]*\{", f.code):
                s = m.end() - 1
                rng.append((s, balanced(f.code, s, "{", "}")))
            for c in f.classes:
                if "PreviewProvider" in c.parents and c.body_start is not None:
                    rng.append((c.body_start, c.body_end))
            self.preview_ranges[f.rel] = rng
        return any(a <= pos < b for a, b in rng)

    def nav_type(self, f, pos, end):
        # A constructor inside an actual call belongs to that call, not to a
        # navigation token from a previous statement in the proximity window.
        contained = self.containing_marker(f, pos)
        if contained is not None:
            return contained
        before = f.code[max(0, pos - 260):pos]
        cut = max(before.rfind("\n\n"), before.rfind(";"))
        before = before[cut + 1:] if cut >= 0 else before
        best, best_d = None, None
        for rx, t in self.markers:
            if t == "clear_to_root":
                continue  # requires a structurally enclosing operation
            for m in rx.finditer(before):
                d = len(before) - m.start()
                if best_d is None or d < best_d:
                    best, best_d = t, d
        if self.after_window:
            after = f.code[end:end + self.after_window]
            cut = min([x for x in (after.find("\n\n"), after.find(";"), after.find("\n}")) if x >= 0] or [len(after)])
            after = after[:cut]
            for rx, t in self.markers:
                if t == "clear_to_root":
                    continue
                m = rx.search(after)
                if m and (best_d is None or m.start() < best_d):
                    best, best_d = t, m.start()
        return best

    def containing_marker(self, f, pos):
        regions = self._marker_regions_cache.get(f.rel)
        if regions is None:
            regions = list(self.marker_regions(f))
            self._marker_regions_cache[f.rel] = regions
        containing = sorted((r for r in regions if r[0] <= pos < r[1]),
                            key=lambda r: (r[1] - r[0], r[2] != "clear_to_root"))
        if not containing:
            return None
        inner = containing[0]
        # Forward is often just the action argument of a stack-changing
        # wrapper. Only override for a directly nested parenthesized action;
        # a separate call in a lambda/body is not part of that action.
        if inner[2] == "forward":
            for outer in containing[1:]:
                if outer[2] not in ("clear", "clear_to_root", "replace"):
                    continue
                if f.code[outer[0]] != "(" or f.code[inner[0]] != "(":
                    continue
                prefix = f.code[outer[0] + 1:inner[0]]
                if re.fullmatch(r"\s*(?:\w+\s*=\s*)?(?:\w+\s*\.\s*)*\w+\s*", prefix):
                    return outer[2]
        return inner[2]

    def innermost_regions(self, f, rx):
        """Для режима contain: выбираем операцию, владеющую созданием экрана."""
        for m in rx.finditer(f.code):
            t = self.containing_marker(f, m.start())
            if t is not None:
                yield m, t

    def marker_regions(self, f):
        code = f.code
        n = len(code)
        for rx, t in self.markers:
            for m in rx.finditer(code):
                i = m.end()
                while i < n and code[i] in " \t\n":
                    i += 1
                parens = closure = None
                if t == "clear_to_root" and i < n and code[i] != "(":
                    # Kotlin infix wrapper: nav clearToRoot Action.Forward(Screen()).
                    call = re.match(r"(?:\w+\s*\.\s*)*(\w+)\s*\(", code[i:])
                    if call and any(mt == "forward" and mr.fullmatch(call.group(1))
                                    for mr, mt in self.markers):
                        start = i + call.end() - 1
                        yield start, balanced(code, start, "(", ")"), t
                    continue
                if i < n and code[i] == "(":
                    j = balanced(code, i, "(", ")")
                    parens = (i, j)
                    i = j
                    while i < n and code[i] in " \t\n":
                        i += 1
                if i < n and code[i] == "{":
                    closure = (i, balanced(code, i, "{", "}"))
                if parens and (closure is None or GENERIC_CTOR.search(code, parens[0] + 1, parens[1])):
                    yield parens[0], parens[1], t
                elif closure:
                    yield closure[0], closure[1], t

    def toggle_condition(self, f, pos, c):
        _, _, start_line = self.ix.enclosing_member(f, f.line_of(pos))
        start = f.pos_of_line(start_line) if start_line else 0
        window = f.code[max(start, pos - 220):pos]
        cond, cond_end = None, None
        if f.lang == "swift":
            for m in re.finditer(r"\b(?:if|guard)\s+([^{\n]+?)\s*(?:else\s*)?\{", window):
                cond, cond_end = m.group(1), m.end()
        else:
            for m in re.finditer(r"\bif\s*\(", window):
                end = balanced(window, m.end() - 1, "(", ")")
                cond, cond_end = window[m.end():end - 1], end
        if cond is None:
            return None
        ids = self.toggles_in_text(cond, f, c)
        if not ids:
            for m in re.finditer(r"(?<![\w.])(\w+)\s*\??\.\s*(\w+)(\s*\(\s*\"([^\"]+)\")?", cond):
                t = self.var_type(f, c, m.group(1), pos)
                if t and self.TOGGLE_TYPE_RX.search(t):
                    ids.append(m.group(4) or f"{t}.{m.group(2)}")
        if not ids:
            return None
        negate = cond.strip().startswith("!")
        is_else = "else" in window[cond_end:]
        on = (not negate) != is_else
        return {"toggles": ids, "on": on}

    def screen_name_rx(self):
        names = sorted(self.screen_by_name, key=len, reverse=True)
        return "|".join(map(re.escape, names))

    def collect_screen_calls(self):
        alt = self.screen_name_rx()
        if not alt:
            return
        rx = re.compile(r"(?<![\w.])(" + alt + r")\s*" + FACTORY + r"\(")
        refs = [(re.compile(p.replace("{SCREEN}", alt)), t) for p, t in (self.P.get("navigation") or {}).get("class_ref_patterns") or []]
        for f in self.ix.files.values():
            code = f.code
            if self.mode == "contain":
                for m, t in self.innermost_regions(f, rx):
                    if t == "none" or self.in_preview(f, m.start()):
                        continue
                    tid = self.target_id(m.group(1), f)
                    if tid:
                        self.add_call_edge(f, m.start(), f.line_of(m.start()), tid, t)
            else:
                for m in rx.finditer(code):
                    before = code[max(0, m.start() - 40):m.start()]
                    if DECL_BEFORE.search(before):
                        continue
                    if f.lang == "java" and re.search(r"\b(?:public|private|protected)\s+$", before):
                        continue
                    if self.in_preview(f, m.start()):
                        continue
                    tid = self.target_id(m.group(1), f)
                    if not tid:
                        continue
                    ntype = self.nav_type(f, m.start(), m.end())
                    if ntype == "none" or (ntype is None and self.require_marker):
                        continue
                    self.add_call_edge(f, m.start(), f.line_of(m.start()), tid, ntype)
            for rrx, t in refs:
                for m in rrx.finditer(code):
                    tid = self.target_id(m.group(1), f)
                    if tid:
                        self.add_call_edge(f, m.start(1), f.line_of(m.start(1)), tid, t)

    def target_id(self, name, f):
        c = self.ix.resolve(name, f)
        return self.node_for_class(c) if c else None

    def add_call_edge(self, f, pos, line, tid, ntype, via=None, owners=None, owner_desc=None, extra=None):
        chains = {}
        evidence = "direct"
        if owners is None:
            owners, owner_desc = self.owner_at(f, pos, line, strict=True)
            if not owners:
                found = self.chain_owners(f, pos, line)
                if found:
                    evidence = "chain"
                    for o, ch in found:
                        if o not in chains or len(ch) < len(chains[o]):
                            chains[o] = ch
                    owners = sorted(chains)
                    if len(owners) > 8:  # общий код многих экранов: не размазываем переход по всем
                        owners, chains = [], {}
            if not owners:
                c0 = self.class_at(f, pos)
                if c0 is not None:
                    owners, owner_desc = self.entry_fallback(c0, f, line)
            if not owners:
                owners, owner_desc = self.owner_at(f, pos, line)
                evidence = "di" if owners else "direct"
        c = self.class_at(f, pos)
        if ntype is None:
            member_kind, _, _ = self.ix.enclosing_member(f, line)
            ntype = "provide" if member_kind == "val" else (self.P.get("navigation") or {}).get("default_type", "forward")
        if ntype == "clear_to_root":
            ntype = "clear"
            extra = dict(extra or {}, popTo="stackRoot", inclusive=False)
        if ntype == "forward" and (self.nodes.get(tid) or {}).get("kind") == "dialog":
            ntype = "dialog"
        cond = self.toggle_condition(f, pos, c) if c else None
        if cond and ntype not in ("clear", "replace", "back", "dialog"):
            ntype = "toggle"
        owners = [o for o in owners if o != tid or ntype in ("replace", "clear")]
        if not owners:
            if c is not None and self.node_for_class(c) == tid:
                return
            u = {"target": tid, "type": ntype, "via": via, "file": f.rel, "line": line,
                 "context": owner_desc, "module": f.module, "cond": cond}
            u.update(extra or {})
            self.unresolved.append(u)
            return
        for o in owners:
            e = {"from": o, "to": tid, "type": ntype, "via": via, "file": f.rel, "line": line,
                 "cond": cond, "provenance": "static", "label": None, "evidence": evidence}
            if chains.get(o):
                e["chain"] = list(reversed(chains[o]))
                if not via:
                    e["via"] = " → ".join(x.split(" (")[0] for x in e["chain"])
            e.update(extra or {})
            self.edges.append(e)

    # ---------- Jetpack Navigation: маршруты ----------

    def route_token(self, text, f):
        t = text.strip()
        t = re.sub(r"^route\s*=\s*", "", t)
        if not t:
            return None
        if t.startswith('"'):
            lit = t[1:t.find('"', 1)] if t.find('"', 1) > 0 else t[1:]
            m = re.match(r"\$\{?([\w.]+)\}?", lit)
            if m:
                head = self.route_token(m.group(1), f)
                return head
            return norm_route(lit) or None
        m = re.match(r"([A-Za-z_][\w.]*)", t)
        if not m:
            return None
        parts = m.group(1).split(".")
        while len(parts) > 1 and (parts[-1] in ("route", "routeName", "name", "path") or parts[-1][0].islower()):
            parts = parts[:-1]
        key = ".".join(parts[-2:])
        if key in self.route_objects:
            return norm_route(self.route_objects[key])
        if key in self.enum_values:
            return norm_route(self.enum_values[key][0])
        cv = self.ix.const_value(parts[-1], f)
        if cv:
            return norm_route(cv)
        if parts[-1][:1].isupper():
            return parts[-1]
        return None

    def first_arg(self, code, open_pos):
        end = balanced(code, open_pos, "(", ")")
        inner = code[open_pos + 1:end - 1]
        depth, cur = 0, []
        for ch in inner:
            if ch in "([{<":
                depth += 1
            elif ch in ")]}>":
                depth -= 1
            if ch == "," and depth == 0:
                break
            cur.append(ch)
        return "".join(cur), inner, end

    def collect_routes(self):
        rcfg = self.P.get("routes") or {}
        if not rcfg.get("enabled"):
            return
        self.route_objects = {}
        obj_rx = re.compile(r"\b(?:data\s+)?object\s+(\w+)\s*:\s*(\w+)\s*\(\s*(?:route\s*=\s*)?\"([^\"]*)\"")
        fn_index = {}
        for f in self.ix.files.values():
            if f.lang != "kotlin":
                continue
            for m in obj_rx.finditer(f.code):
                self.route_objects[f"{m.group(2)}.{m.group(1)}"] = m.group(3)
            for m in re.finditer(r"^(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:private|internal|public)\s+)?fun\s+([A-Z]\w*)\s*\(", f.code, re.M):
                fn_index.setdefault(m.group(1), (f, f.line_of(m.start(1)), m.start()))
        register = rcfg.get("register") or {}
        graph_kw = rcfg.get("graph") or []
        host_kw = rcfg.get("host") or []
        reg_rx = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, list(register) + graph_kw + host_kw)) + r")\s*(?:<\s*([\w.]+)\s*>)?\s*([({])")
        self.route_blocks = {}
        routes = {}
        aliases = {}
        starts = []
        for f in self.ix.files.values():
            if f.lang != "kotlin" or not any(k + "(" in f.code or k + "<" in f.code or k + " {" in f.code for k in register):
                continue
            code = f.code
            for m in reg_rx.finditer(code):
                kw, typ, br = m.group(1), m.group(2), m.group(3)
                before = code[max(0, m.start() - 30):m.start()]
                if re.search(r"\bfun\s+(?:[\w.]+\.)?$", before):
                    continue
                inner = ""
                i = m.start(3)
                if br == "(":
                    _, inner, i = self.first_arg(code, i)
                    while i < len(code) and code[i] in " \t\n":
                        i += 1
                if i >= len(code) or code[i] != "{":
                    continue
                body_end = balanced(code, i, "{", "}")
                line = f.line_of(m.start())
                if kw in host_kw or kw in graph_kw:
                    sm = re.search(r"\bstartDestination\s*=\s*([^,\n)]+)", inner)
                    start = self.route_token(sm.group(1), f) if sm else None
                    if kw in graph_kw:
                        rm = re.search(r"\broute\s*=\s*([^,\n)]+)", inner)
                        groute = self.route_token(typ, f) if typ else (self.route_token(rm.group(1), f) if rm else None)
                        if groute and start:
                            aliases[groute] = start
                    elif start:
                        starts.append((f, line, start))
                    continue
                token = typ or (re.search(r"\broute\s*=\s*([^,\n)]+)", inner).group(1) if re.search(r"\broute\s*=", inner) else inner.split(",")[0])
                route = self.route_token(token, f) if token else None
                if not route:
                    continue
                body = code[i:body_end]
                calls = [x for x in re.findall(r"(?<![\w.])([A-Z]\w*)\s*\(", body) if x in fn_index]
                pref = [x for x in calls if re.search(r"(Screen|Route|Page|Content|Dialog|Sheet)$", x)]
                cls = (pref or calls or [None])[0]
                nid = f"route:{route}"
                if nid not in self.nodes:
                    if cls:
                        df, dline, _ = fn_index[cls]
                        self.nodes[nid] = self.new_node(nid, register.get(kw, "screen"), cls, cls, df, dline, route=route)
                        fs = fn_index[cls][2]
                        b = df.code.find("{", fs)
                        if b > 0:
                            self.node_spans[nid] = (fs, balanced(df.code, b, "{", "}"))
                    else:
                        self.nodes[nid] = self.new_node(nid, register.get(kw, "screen"), route, route, f, line, route=route)
                routes[route] = nid
                self.route_blocks.setdefault(f.rel, []).append((i, body_end, nid))
                # Диплинки маршрута: deepLinks = listOf(navDeepLink { uriPattern = "..." }) или navDeepLink<T>(basePath = "...").
                for uri in re.findall(r"(?:uriPattern|basePath)\s*=\s*\"([^\"]+)\"", inner):
                    dl = self.make_node(f"dl:{uri}", "deeplink", uri, f, line)
                    self.edges.append({"from": dl, "to": nid, "type": "deeplink", "via": None, "file": f.rel, "line": line,
                                       "cond": None, "provenance": "static", "label": None, "evidence": "declared"})
                if cls:
                    self.fn_routes.setdefault(cls, set()).add(nid)
        for g, s in aliases.items():
            if s in routes:
                routes.setdefault(g, routes[s])
        self.routes = routes
        self.log(f"  маршрутов (route): {len(routes)}")
        for f, line, start in starts:
            if start in routes:
                nid = self.make_node(f"start:{f.rel.split('/')[-1]}", "entry", "NavHost " + f.rel.split("/")[-1], f, line)
                self.edges.append({"from": nid, "to": routes[start], "type": "provide", "via": None, "file": f.rel,
                                   "line": line, "cond": None, "provenance": "static", "label": None, "evidence": "declared"})
        self.fn_ranges = {}
        for name, (f, _, start) in fn_index.items():
            if name in self.fn_routes:
                b = f.code.find("{", start)
                if b > 0:
                    self.fn_ranges.setdefault(f.rel, []).append((b, balanced(f.code, b, "{", "}"), name))
        self.link_viewmodels()
        nav_rx = re.compile(r"(?<![\w])(?:\w+\s*\.\s*)?(" + "|".join(map(re.escape, rcfg.get("navigate") or ["navigate"])) + r")\s*\(")
        clear_rx = re.compile("|".join(map(re.escape, rcfg.get("clear_markers") or ["popUpTo"])))
        for f in self.ix.files.values():
            if f.lang != "kotlin":
                continue
            code = f.code
            for m in nav_rx.finditer(code):
                before = code[max(0, m.start() - 30):m.start()]
                if re.search(r"\bfun\s+(?:[\w.]+\.)?$", before):
                    continue
                arg, inner, end = self.first_arg(code, m.end() - 1)
                route = self.route_token(arg, f)
                tid = routes.get(route) if route else None
                if not tid:
                    continue
                tail = code[end:end + 200]
                region = inner
                if tail.lstrip().startswith("{"):
                    b = code.index("{", end)
                    region += code[b:balanced(code, b, "{", "}")]
                extra = self.pop_up_to(region, f, routes)
                if extra:
                    # Куда вернёт «Назад», решает build.py по popTo и inclusive; здесь только «очистка всего графа».
                    ntype = "clear" if extra["popTo"] == "graph" and extra["inclusive"] else "forward"
                else:
                    ntype = "clear" if clear_rx.search(inner) or (tail.lstrip().startswith("{") and clear_rx.search(tail)) else "forward"
                line = f.line_of(m.start())
                owners = self.route_owner(f, m.start())
                if owners:
                    self.add_call_edge(f, m.start(), line, tid, ntype, owners=owners, owner_desc="route", extra=extra)
                else:
                    self.add_call_edge(f, m.start(), line, tid, ntype, extra=extra)

    POP_RX = re.compile(r"popUpTo\s*(?:<\s*([\w.]+)\s*>\s*)?\(\s*((?:[^(){}]|\([^()]*\))*)\)")

    def pop_up_to(self, region, f, routes):
        """popUpTo(...) в вызове navigate: до какого экрана очищается стек и включительно ли.
        popTo: id узла, "start" (стартовый экран графа), "graph" (весь граф) или "?имя", если не распознано."""
        m = self.POP_RX.search(region)
        if not m:
            return None
        arg = (m.group(1) or m.group(2) or "").strip()
        inclusive = bool(re.search(r"inclusive\s*=\s*true", region[m.end():m.end() + 160]))
        if re.fullmatch(r"0|[\w.()]*graph\.id|[\w.()]*graph\.(?:route|startDestinationRoute)?", arg) and "start" not in arg.lower():
            target = "graph"
        elif re.search(r"findStartDestination|startDestination", arg):
            target = "start"
        else:
            route = self.route_token(arg, f) if arg else None
            target = routes.get(route) if route else None
            target = target or ("?" + arg[:60])
        return {"popTo": target, "inclusive": inclusive}

    def collect_manifests(self):
        """AndroidManifest.xml: активность с MAIN/LAUNCHER — старт приложения, intent-filter с VIEW и <data> — диплинки."""
        act_rx = re.compile(r"<activity\b([^>]*?)(/?)>", re.S)
        attr_rx = re.compile(r"([\w:]+)\s*=\s*\"([^\"]*)\"")
        for relp in self.ix.iter_files((".xml",)):
            if not relp.endswith("AndroidManifest.xml"):
                continue
            try:
                with open(os.path.join(self.root, relp), encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            f = _XmlFile(relp, text, self.ix.module_of(relp), self.ix.feature_of(relp, self.ix.module_of(relp)))
            for m in act_rx.finditer(text):
                attrs = dict(attr_rx.findall(m.group(1)))
                cls = attrs.get("android:name", "").split(".")[-1]
                lst = self.screen_by_name.get(cls) or []
                nid = self.node_for_class(lst[0]) if lst else None
                if not nid or m.group(2):
                    continue
                end = text.find("</activity>", m.end())
                body = text[m.end():end if end > 0 else len(text)]
                line = text.count("\n", 0, m.start()) + 1
                for fm in re.finditer(r"<intent-filter\b.*?</intent-filter>", body, re.S):
                    flt = fm.group(0)
                    fline = line + body.count("\n", 0, fm.start())
                    if "android.intent.action.MAIN" in flt and "android.intent.category.LAUNCHER" in flt:
                        en = self.make_node(f"app:{cls}.launcher", "entry", f"{cls} (LAUNCHER)", f, fline)
                        self.edges.append({"from": en, "to": nid, "type": "provide", "via": None, "file": relp, "line": fline,
                                           "cond": None, "provenance": "static", "label": None, "evidence": "declared"})
                    if "android.intent.action.VIEW" not in flt:
                        continue
                    datas = [dict(attr_rx.findall(d)) for d in re.findall(r"<data\b([^>]*)>", flt)]
                    schemes = [d["android:scheme"] for d in datas if d.get("android:scheme")] or ["https"]
                    hosts = [d["android:host"] for d in datas if d.get("android:host")] or [""]
                    paths = [d.get("android:path") or d.get("android:pathPrefix") or d.get("android:pathPattern")
                             for d in datas if d.get("android:path") or d.get("android:pathPrefix") or d.get("android:pathPattern")] or [""]
                    for sc in schemes:
                        for h in hosts:
                            uri = f"{sc}://{h}{paths[0]}"
                            dl = self.make_node(f"dl:{uri}", "deeplink", uri, f, fline)
                            self.edges.append({"from": dl, "to": nid, "type": "deeplink", "via": None, "file": relp,
                                               "line": fline, "cond": None, "provenance": "static", "label": None, "evidence": "declared"})

    def route_owner(self, f, pos):
        best = None
        for s, e, nid in self.route_blocks.get(f.rel, []):
            if s <= pos < e and (best is None or s > best[0]):
                best = (s, nid)
        if best:
            return [best[1]]
        for s, e, name in self.fn_ranges.get(f.rel, []):
            if s <= pos < e:
                return sorted(self.fn_routes.get(name, ()))
        return []

    # ---------- Android nav graph XML ----------

    def collect_nav_graphs(self):
        if not self.P.get("nav_graph_xml"):
            return
        tag_rx = re.compile(r"<(/?)(fragment|dialog|activity|action|deepLink|navigation|include)\b([^>]*?)(/?)>", re.S)
        attr_rx = re.compile(r"([\w:]+)\s*=\s*\"([^\"]*)\"")
        count = 0
        for relp in self.ix.iter_files((".xml",)):
            if "/res/navigation" not in "/" + relp:
                continue
            try:
                with open(os.path.join(self.root, relp), encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            count += 1
            f = _XmlFile(relp, text, self.ix.module_of(relp), self.ix.feature_of(relp, self.ix.module_of(relp)))
            ids, stack, actions, deeplinks, start = {}, [], [], [], None
            for m in tag_rx.finditer(text):
                closing, tag, attrs, selfclose = m.group(1), m.group(2), dict(attr_rx.findall(m.group(3))), m.group(4)
                line = text.count("\n", 0, m.start()) + 1
                if closing:
                    if stack and stack[-1][0] == tag:
                        stack.pop()
                    continue
                if tag == "navigation":
                    if start is None:
                        start = attrs.get("app:startDestination", "").split("/")[-1]
                    if not selfclose:
                        stack.append((tag, None))
                    continue
                if tag in ("fragment", "dialog", "activity"):
                    did = attrs.get("android:id", "").split("/")[-1]
                    cls = attrs.get("android:name", "").split(".")[-1]
                    nid = None
                    if cls:
                        lst = self.screen_by_name.get(cls) or []
                        nid = self.node_for_class(lst[0]) if lst else None
                        if not nid:
                            nid = self.make_node(cls, "dialog" if tag == "dialog" else "screen", cls, f, line)
                    ids[did] = nid
                    if not selfclose:
                        stack.append((tag, did))
                    continue
                owner = next((d for t, d in reversed(stack) if d), None)
                if tag == "action":
                    actions.append((owner, attrs.get("app:destination", "").split("/")[-1],
                                    attrs.get("app:popUpTo", "").split("/")[-1] or None,
                                    attrs.get("app:popUpToInclusive") == "true", line))
                elif tag == "deepLink" and owner:
                    deeplinks.append((owner, attrs.get("app:uri", ""), line))
            for owner, dest, pop, inclusive, line in actions:
                src, dst = ids.get(owner), ids.get(dest)
                if not dst:
                    continue
                extra = None
                if pop:
                    extra = {"popTo": ids.get(pop) or ("graph" if pop not in ids else "?" + pop), "inclusive": inclusive}
                t = "clear" if extra and extra["popTo"] == "graph" and inclusive else (
                    "dialog" if self.nodes.get(dst, {}).get("kind") == "dialog" else "forward")
                if src:
                    e = {"from": src, "to": dst, "type": t, "via": None, "file": relp, "line": line,
                         "cond": None, "provenance": "static", "label": None, "evidence": "declared"}
                    e.update(extra or {})
                    self.edges.append(e)
            for owner, uri, line in deeplinks:
                dst = ids.get(owner)
                if dst and uri:
                    dl = self.make_node(f"dl:{uri}", "deeplink", uri, f, line)
                    self.edges.append({"from": dl, "to": dst, "type": "deeplink", "via": None, "file": relp, "line": line,
                                       "cond": None, "provenance": "static", "label": None, "evidence": "declared"})
            if start and ids.get(start):
                en = self.make_node(f"start:{relp.split('/')[-1]}", "entry", "nav graph " + relp.split("/")[-1], f, 1)
                self.edges.append({"from": en, "to": ids[start], "type": "provide", "via": None, "file": relp, "line": 1,
                                   "cond": None, "provenance": "static", "label": None, "evidence": "declared"})
        self.log(f"  nav graph XML: {count}")

    # ---------- feature API ----------

    def collect_feature_api_calls(self):
        api_targets = {}
        for e in self.edges:
            n = self.nodes.get(e["from"])
            if n and n["kind"] == "entry" and n.get("api"):
                api_targets.setdefault((n["api"], n["member"]), []).append(e)
        if not api_targets:
            return
        members = sorted({m for _, m in api_targets}, key=len, reverse=True)
        rx = re.compile(r"\b(\w+)\s*\.\s*(" + "|".join(map(re.escape, members)) + r")\b(\s*\()?")
        for f in self.ix.files.values():
            for m in rx.finditer(f.code):
                recv, member = m.group(1), m.group(2)
                c = self.class_at(f, m.start())
                if c is None:
                    continue
                recv_type = dict(c.params).get(recv)
                if recv_type is None:
                    continue
                for (api, mem), edges in api_targets.items():
                    if mem != member or recv_type != api:
                        continue
                    line = f.line_of(m.start())
                    for e in edges:
                        t = e["type"] if e["type"] != "provide" else "tab"
                        self.add_call_edge(f, m.start(), line, e["to"], t, via=f"{api}.{member}")

    # ---------- аналитика ----------

    def index_catalog(self):
        an = self.P.get("analytics") or {}
        for f in self.ix.files.values():
            if an.get("catalog_kotlin_objects") and f.lang == "kotlin":
                for m in METRIC_OBJ_RE.finditer(f.code):
                    nm = METRIC_NAME_RE.search(f.code[m.end():m.end() + 600])
                    if nm:
                        self.metric_names[f"{m.group(2)}.{m.group(1)}"] = nm.group(1)
            for c in f.classes:
                if c.body_start is None:
                    continue
                body = f.code[c.body_start + 1:c.body_end - 1]
                if f.lang == "kotlin" and re.search(r"\benum\s+class\s+" + re.escape(c.name) + r"\b", f.code[max(0, c.pos - 40):c.pos + len(c.name) + 6]):
                    head = body.split(";")[0]
                    for m in re.finditer(r"(?:^|,)\s*([A-Z]\w*)\s*\(\s*(?:\w+\s*=\s*)?\"((?:[^\"\\]|\\.)*)\"", head):
                        self.enum_values[f"{c.name}.{m.group(1)}"] = (m.group(2), c.name)
                elif f.lang == "swift" and c.kind == "enum":
                    for cm in re.finditer(r"\bcase\s+([^\n{]+)", body):
                        for part in cm.group(1).split(","):
                            pm = re.match(r"\s*(\w+)\s*(?:=\s*\"((?:[^\"\\]|\\.)*)\")?", part)
                            if pm and not part.strip().startswith("."):
                                self.enum_values[f"{c.name}.{pm.group(1)}"] = (pm.group(2) or pm.group(1), c.name)
        for k, (v, en) in self.enum_values.items():
            if an.get("catalog_enums") and EVENT_ENUM_RE.search(en):
                self.metric_names.setdefault(k, v)
        self.implicit_events = {}
        for k, v in self.metric_names.items():
            self.implicit_events.setdefault(k.split(".")[-1], set()).add(v)

    def resolve_event(self, token, f):
        if token.startswith('"'):
            v = token[1:-1]
            if "$" in v or "\\(" in v:
                v = re.sub(r"\$\{?(\w+)\}?|\\\((\w+)\)", lambda m: "{" + (m.group(1) or m.group(2)) + "}", v)
            return v
        if token.startswith("."):
            vals = self.implicit_events.get(token[1:])
            return next(iter(vals)) if vals and len(vals) == 1 else None
        if "." in token:
            parts = token.split(".")
            key = ".".join(parts[-2:])
            if key in self.metric_names:
                return self.metric_names[key]
            return self.ix.const_value(parts[-1], f)
        return self.ix.const_value(token, f)

    def events_in_text(self, text, f):
        found = []
        for rx in self.send_rx + self.name_arg_rx:
            for m in rx.finditer(text):
                v = self.resolve_event(m.group(1), f)
                if v and looks_like_event(v):
                    found.append((v, m.start()))
        for m in re.finditer(r"\b([A-Z]\w*)\.([A-Za-z]\w*)\b", text):
            key = f"{m.group(1)}.{m.group(2)}"
            if key in self.metric_names:
                found.append((self.metric_names[key], m.start()))
        families = self.metric_families_in(f)
        if families:
            for m in re.finditer(r"(?<![\w.])([A-Z]\w*)\b(?!\s*\.)", text):
                for fam in families:
                    key = f"{fam}.{m.group(1)}"
                    if key in self.metric_names:
                        found.append((self.metric_names[key], m.start()))
                        break
        return found

    def metric_families_in(self, f):
        cached = getattr(f, "_metric_families", None)
        if cached is not None:
            return cached
        if self._all_families is None:
            self._all_families = {k.split(".")[0] for k in self.metric_names if "." in k}
        words = set(re.findall(r"\w+", f.code))
        fams = sorted(fam for fam in self._all_families if fam in words)
        f._metric_families = fams
        return fams

    def facade_methods(self, c):
        key = id(c)
        if key in self.facades:
            return self.facades[key]
        res = {}
        if c.body_start is not None:
            f = c.file
            body = f.code[c.body_start:c.body_end]
            fun_rx = r"\bfunc\s+(\w+)\s*(?:<[^>]*>)?\s*\(" if f.lang == "swift" else (
                r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)\s*\(" if f.lang == "kotlin" else
                r"^\s*(?:(?:public|private|protected|static|final|synchronized)\s+)*[\w<>\[\]]+\s+(\w+)\s*\([^;]*\)\s*\{")
            funs = list(re.finditer(fun_rx, body, re.M))
            for i, m in enumerate(funs):
                end = funs[i + 1].start() if i + 1 < len(funs) else len(body)
                evs = self.events_in_text(body[m.start():end], f)
                if evs:
                    res.setdefault(m.group(1), [])
                    for v, p in evs:
                        res[m.group(1)].append((v, f.line_of(c.body_start + m.start() + p)))
            calls = {}
            for i, m in enumerate(funs):
                end = funs[i + 1].start() if i + 1 < len(funs) else len(body)
                calls[m.group(1)] = set(re.findall(r"\b(\w+)\s*\(", body[m.end():end]))
            for name in list(calls):
                for callee in sorted(calls[name]):
                    if callee in res and callee != name:
                        res.setdefault(name, [])
                        for item in res[callee]:
                            if item not in res[name]:
                                res[name].append(item)
        self.facades[key] = res
        return res

    def collect_events_for(self, n, files_and_classes):
        seen = set()
        for f, c in files_and_classes:
            text = f.code if c is None else f.code[c.body_start or 0:c.body_end or len(f.code)]
            for v, p in self.events_in_text(text, f):
                if v not in seen:
                    seen.add(v)
                    n["events"].append({"name": v, "via": f.rel.split("/")[-1], "file": f.rel,
                                        "line": f.line_of((c.body_start or 0) + p if c else p)})
            if c is None:
                continue
            for pname, ptype in c.params:
                pc = self.ix.resolve(ptype, f)
                if pc is None or pc is c:
                    continue
                impls = [pc] + [x for x in self.ix.implementers.get(pc.name, []) if x.file.module == pc.file.module]
                for ic in impls:
                    methods = self.facade_methods(ic)
                    if not methods:
                        continue
                    for mm in re.finditer(r"\b" + re.escape(pname) + r"\??\s*\.\s*(\w+)\s*\(", text):
                        for v, line in methods.get(mm.group(1), []):
                            if v not in seen:
                                seen.add(v)
                                n["events"].append({"name": v, "via": f"{ic.name}.{mm.group(1)}", "file": ic.file.rel, "line": line})

    # ---------- тогглы ----------

    def index_toggles(self):
        d = self.toggle_delegate
        if not d:
            return
        drx = re.compile(d["regex"], re.S)
        prx = re.compile(d["prop_regex"]) if d.get("prop_regex") else None
        hint = d.get("file_hint")
        for f in self.ix.files.values():
            if hint and hint not in f.code:
                continue
            delegates = {}
            for m in drx.finditer(f.code):
                block = m.group(2)
                ident = None
                for key in d.get("id_keys") or []:
                    km = re.search(key + r"\s*=\s*([A-Z][A-Z0-9_]+|\"[^\"]+\")", block)
                    if km:
                        tok = km.group(1)
                        ident = tok[1:-1] if tok.startswith('"') else (self.ix.const_value(tok, f) or tok)
                        break
                if ident:
                    delegates[m.group(1)] = ident
            props = dict((k, [v]) for k, v in delegates.items())
            if prx:
                for m in prx.finditer(f.code):
                    expr = m.group(2)
                    ids = [delegates[x] for x in delegates if re.search(r"\b" + re.escape(x) + r"\b", expr)]
                    for other, oids in list(props.items()):
                        if other != m.group(1) and re.search(r"\b" + re.escape(other) + r"\b", expr):
                            ids.extend(oids)
                    if ids:
                        props[m.group(1)] = sorted(set(ids))
            for c in f.classes:
                for prop, ids in props.items():
                    self.toggle_props.setdefault(prop, {})[c.name] = ids
                    for p in c.parents:
                        self.toggle_props[prop][p] = ids

    def toggle_id(self, arg, f):
        a = arg.strip()
        if a.startswith('"'):
            return a.strip('"')
        a = a.split(",")[0].strip()
        if re.fullmatch(r"[A-Z][A-Z0-9_]+", a):
            return self.ix.const_value(a, f) or a
        m = re.search(r"\.?(\w+)$", a)
        return m.group(1) if m else None

    def toggles_in_text(self, text, f, c):
        ids = []
        if self.toggle_props and c is not None:
            params = dict(c.params)
            for m in re.finditer(r"\b(\w+)\s*\.\s*(\w+)\b", text):
                owners = self.toggle_props.get(m.group(2))
                if not owners:
                    continue
                t = params.get(m.group(1))
                if t and t in owners:
                    ids.extend(owners[t])
        for rx in self.toggle_call_rx:
            for m in rx.finditer(text):
                tid = self.toggle_id(m.group(1), f)
                if tid:
                    ids.append(tid)
        return sorted(set(ids))

    def collect_toggles_for(self, n, files_and_classes):
        ids = set(n["toggles"])
        for f, c in files_and_classes:
            ids.update(self.toggles_in_text(f.code if c is None else f.code[c.body_start or 0:c.body_end or len(f.code)], f, c))
        n["toggles"] = sorted(ids)

    # ---------- сеть ----------

    def index_endpoints(self):
        net = self.P.get("network") or {}
        rxs = [re.compile(x) for x in net.get("endpoint_regex") or []]
        req_rx = re.compile(net["request_types_regex"]) if net.get("request_types_regex") else None
        for f in self.ix.files.values():
            for rx in rxs:
                for m in rx.finditer(f.code):
                    tok = m.group("ep")
                    ep = tok[1:-1] if tok.startswith('"') else self.ix.const_value(tok, f)
                    if not ep:
                        continue
                    method = m.groupdict().get("method")
                    if method:
                        ep = f"{method.upper()} {ep}"
                    c = self.class_at(f, m.start())
                    if c is None:
                        continue
                    line = f.line_of(m.start())
                    _, fn, _ = self.ix.enclosing_member(f, line)
                    g = None
                    if req_rx:
                        for g in req_rx.finditer(f.code[max(0, m.start() - 400):m.start()]):
                            pass
                    self.endpoints_by_class.setdefault(id(c), []).append({
                        "endpoint": ep, "service": c.name, "fn": fn,
                        "request": g.group(1) if g else None, "response": g.group(2) if g else None,
                        "file": f.rel, "line": line})

    def reachable_endpoints(self, start_classes, limit_depth=6):
        seen = set()
        queue = [(c, 0) for c in start_classes]
        out = []
        while queue:
            c, d = queue.pop(0)
            if id(c) in seen:
                continue
            seen.add(id(c))
            for e in self.endpoints_by_class.get(id(c), []):
                if e not in out:
                    out.append(e)
            if d >= limit_depth:
                continue
            for _, t in c.params:
                tc = self.ix.resolve(t, c.file)
                if tc is None:
                    continue
                queue.append((tc, d + 1))
                for impl in self.ix.implementers.get(tc.name, []):
                    queue.append((impl, d + 1))
        return out

    # ---------- сборка ----------

    def repo_ancestors(self, c, depth=0):
        out = []
        if depth > 5:
            return out
        for p in c.parents:
            pc = self.ix.resolve(p, c.file)
            if pc is None or pc is c or pc.kind != "class" or (self.core_prefixes and pc.file.module.startswith(self.core_prefixes)):
                continue
            out.append(pc)
            out.extend(self.repo_ancestors(pc, depth + 1))
        return out

    def enrich_nodes(self):
        for nid, n in self.nodes.items():
            if n["kind"] not in ("screen", "dialog"):
                continue
            f = self.ix.files.get(n["file"])
            if f is None:
                continue
            screen_cls = next((c for c in f.classes if c.name == n["cls"]), None)
            span = self.screen_span(n, f)
            parts = [(f, _Span(span[0], span[1], n["cls"]) if span else None)]
            vm_classes = []
            for vm in n["vms"]:
                vf = self.ix.files.get(vm["file"])
                vc = next((c for c in vf.classes if c.name == vm["cls"]), None) if vf else None
                if vc is not None and vc.body_start is not None:
                    parts.append((vf, vc))
                    vm_classes.append(vc)
                    for anc in self.repo_ancestors(vc):
                        parts.append((anc.file, anc))
                        vm_classes.append(anc)
            if screen_cls is not None and screen_cls.body_start is not None:
                parts.append((f, screen_cls))
                if not vm_classes:
                    vm_classes.append(screen_cls)
            self.collect_events_for(n, parts)
            self.collect_toggles_for(n, parts)
            eps = self.reachable_endpoints(vm_classes)
            n["endpoints"] = eps[:40]
            n["endpointsTruncated"] = len(eps) > 40

    def member_text(self, f, line):
        lines = f.code.split("\n")
        _, _, start = self.ix.enclosing_member(f, line)
        start = start or line
        indent = len(lines[start - 1]) - len(lines[start - 1].lstrip())
        end = start
        while end < len(lines):
            l = lines[end]
            if l.strip() and len(l) - len(l.lstrip()) <= indent and not l.strip().startswith((")", "}", ".")):
                break
            end += 1
        return "\n".join(lines[start - 1:end])

    def dedupe_edges(self):
        seen = {}
        out = []
        for e in self.edges:
            key = (e["from"], e["to"], e["type"], e["via"], e.get("popTo"), e.get("inclusive"))
            if key in seen:
                seen[key]["sites"].append(f"{e['file']}:{e['line']}")
                continue
            e["sites"] = [f"{e['file']}:{e['line']}"]
            seen[key] = e
            out.append(e)
        backs = {(e["from"], e["to"], e["via"]) for e in out if e["type"] == "back"}
        out = [e for e in out if not (e["type"] == "clear" and not e.get("popTo") and (e["from"], e["to"], e["via"]) in backs)]
        for i, e in enumerate(out):
            e["id"] = f"E{i + 1}"
        self.edges = out
        for i, u in enumerate(self.unresolved):
            u["id"] = f"U{i + 1}"

    def run(self, screens_only=False):
        self.fn_routes = {}
        self.fn_ranges = {}
        self.route_blocks = {}
        self.node_spans = {}
        self.find_screens()
        if self.mode == "contain":
            self.discover_nav_targets()
        self.materialize_screens()
        self.link_viewmodels()
        self.build_injection_index()
        if (self.P.get("owners") or {}).get("via_construction"):
            self.build_construction_index()
        if not screens_only:
            self.index_catalog()
            self.index_toggles()
            self.index_endpoints()
        self.log("Ищу переходы...")
        self.collect_screen_calls()
        self.collect_routes()
        self.collect_nav_graphs()
        self.collect_manifests()
        self.collect_feature_api_calls()
        if not screens_only:
            self.log("Собираю события, тогглы и запросы...")
            self.enrich_nodes()
            for n in self.nodes.values():
                if n["kind"] not in ("entry", "deeplink"):
                    continue
                f = self.ix.files.get(n["file"])
                if f is None:
                    continue
                c = self.class_at(f, f.pos_of_line(n["line"]))
                if c is None:
                    continue
                if n["kind"] == "deeplink":
                    self.collect_toggles_for(n, [(f, c)])
                else:
                    n["toggles"] = self.toggles_in_text(self.member_text(f, n["line"]), f, c)
        self.dedupe_edges()


class _Span:
    """Фрагмент файла (тело функции-экрана или класса), который обрабатывается как класс без зависимостей."""

    def __init__(self, start, end, name=""):
        self.body_start = start
        self.body_end = end
        self.params = []
        self.name = name


class _XmlFile:
    def __init__(self, rel, text, module, feature):
        self.rel = rel
        self.raw = text
        self.code = text
        self.lines = text.split("\n")
        self.module = module
        self.feature = feature
        self.lang = "xml"


def select_scope(sc, scopes):
    if scopes == ["all"]:
        in_scope = set(sc.nodes)
    else:
        norm = [s.rstrip("/") + "/" for s in scopes]
        in_scope = {nid for nid, n in sc.nodes.items()
                    if any((n["file"] + "/").startswith(s) or (n["module"] + "/").startswith(s) or (n["feature"] + "/").startswith(s) for s in norm)}
    edges = [e for e in sc.edges if e["from"] in in_scope or e["to"] in in_scope]
    used = set(in_scope)
    for e in edges:
        used.add(e["from"])
        used.add(e["to"])
    nodes = []
    for nid in sorted(used):
        n = dict(sc.nodes[nid])
        n["inScope"] = nid in in_scope
        if not n["inScope"]:
            n["events"], n["endpoints"] = [], []
        nodes.append(n)
    if scopes == ["all"]:
        unresolved = list(sc.unresolved)
    else:
        unresolved = [u for u in sc.unresolved if any((u["file"] + "/").startswith(s) for s in norm) or u["target"] in in_scope]
    present = {n["id"] for n in nodes}
    for u in unresolved:
        mod = u["module"]
        cands = sorted(nid for nid, n in sc.nodes.items()
                       if n["kind"] in ("screen", "dialog") and n["module"] == mod and nid != u["target"] and nid in present)
        u["candidates"] = cands[:25]
    return nodes, edges, unresolved


def main():
    ap = argparse.ArgumentParser(description="Сбор фактов для карты мобильного приложения")
    ap.add_argument("--scope", nargs="+", help="пути фич/модулей (как в --list-features) или all")
    ap.add_argument("--list-features", action="store_true", help="показать фичи и число экранов в них")
    ap.add_argument("--root", default=".", help="корень репозитория")
    ap.add_argument("--profile", default=None, help="файл профиля (по умолчанию .gigacode/app-map.profile.json или build/app-map/profile.json)")
    ap.add_argument("--preset", default=None, help="взять готовый пресет вместо профиля")
    ap.add_argument("--out", default=None, help="каталог результата (по умолчанию build/app-map/<имя>)")
    ap.add_argument("--name", default=None, help="имя карты (по умолчанию из scope)")
    ap.add_argument("--include-debug", action="store_true", help="включить экраны debug-меню")
    args = ap.parse_args()
    util.setup_console()
    args.scope = util.norm_scope(args.scope)

    root = os.path.abspath(args.root)
    try:
        prof, src = profiles.load(root, args.profile, args.preset)
    except profiles.ProfileError as e:
        print(f"ОШИБКА: {e}")
        return 2
    print(f"Профиль: {src} ({' → '.join(prof['chain'])}), платформа {prof['platform']}")
    if not args.list_features and not args.scope:
        print("ОШИБКА: укажи --scope <путь> или --scope all (список фич: --list-features)")
        return 2

    index = build_index(root, prof)
    if not index.files:
        print(f"ОШИБКА: в {root} нет исходников {', '.join(prof['languages'])}. Запусти из корня репозитория мобильного приложения.")
        return 2
    sc = Scanner(root, prof, args.include_debug, index=index)

    if args.list_features:
        sc.run(screens_only=True)
        counts = {}
        for n in sc.nodes.values():
            if n["kind"] in ("screen", "dialog"):
                counts[n["feature"]] = counts.get(n["feature"], 0) + 1
        print()
        print("Фичи (путь для --scope и число экранов):")
        for feat, cnt in sorted(counts.items(), key=lambda x: (-x[1], x[0])):
            print(f"  {feat}  —  {cnt}")
        if not counts:
            print("  экраны не найдены: профиль не подходит проекту, запусти profile_tool.py detect")
        return 0

    scopes = args.scope
    if scopes != ["all"]:
        for s in scopes:
            if not os.path.isdir(os.path.join(root, s)):
                print(f"ОШИБКА: каталог {s} не найден. Список фич: --list-features")
                return 2
    name = args.name or ("app" if scopes == ["all"] else "+".join(s.rstrip("/").split("/")[-1] for s in scopes))
    out = os.path.abspath(args.out or os.path.join(root, "build", "app-map", name))
    os.makedirs(out, exist_ok=True)

    sc.run()
    nodes, edges, unresolved = select_scope(sc, scopes)
    gi = git_info(root)
    facts = {
        "meta": {
            "schemaVersion": util.SCHEMA_VERSION, "name": name, "scope": scopes, "app": os.path.basename(root), "version": app_version(root, prof),
            "platform": prof["platform"], "profile": prof["chain"],
            "commit": gi["commit"], "branch": gi["branch"],
            "generatedAt": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        },
        "nodes": nodes, "edges": edges, "unresolved": unresolved,
    }
    facts["meta"]["factsHash"] = history.facts_hash(facts)
    prev = history.read_json(os.path.join(out, "app-map.json"), {}) or {}
    prev_meta = prev.get("meta") or {}
    path = os.path.join(out, "facts.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(facts, fh, ensure_ascii=False, indent=1)

    screens = [n for n in nodes if n["inScope"] and n["kind"] in ("screen", "dialog")]
    print()
    print(f"Карта «{name}»: экранов {len(screens)}, узлов всего {len(nodes)}, переходов {len(edges)}, "
          f"мест без источника {len(unresolved)}")
    print(f"Событий на экранах: {sum(len(n['events']) for n in screens)}, "
          f"тогглов: {len({t for n in nodes for t in n['toggles']})}, "
          f"кандидатов эндпоинтов (DI): {len({e['endpoint'] for n in screens for e in n['endpoints']})}")
    amb = sc.ix.ambiguous or {}
    if amb:
        top = sorted(amb.items(), key=lambda x: -x[1])[:5]
        print(f"Неоднозначные имена классов (несколько классов с одним именем, нужный не определить по импорту): "
              f"{len(amb)} — " + ", ".join(f"{k} ×{v}" for k, v in top) + ". Переходы на них не рисуются, чтобы не угадывать")
    print(f"Готово: {rel(path, root)}")
    if prev_meta:
        where = ", ".join(x for x in (prev_meta.get("commit") and "коммит " + prev_meta["commit"],
                                      prev_meta.get("branch") and "ветка " + prev_meta["branch"],
                                      (prev_meta.get("generatedAt") or "")[:16].replace("T", " ")) if x)
        if prev_meta.get("factsHash") == facts["meta"]["factsHash"] and os.path.isfile(os.path.join(out, "app-map.html")):
            print(f"Карта не изменилась с прошлой сборки ({where}). Шаги 4–5 не нужны: переходи к сборке карты (шаг 6).")
        else:
            print(f"Есть прошлая сборка этой карты ({where}). Модель получит задания только по новым и изменённым местам.")
    named = screenish_classes(index, prof["platform"], scope_prefixes(scopes), prof)
    if not screens and not named:
        print("ВНИМАНИЕ: в этом scope не найдено ни одного экрана. Проверь путь (profile_tool.py features).")
        return 0
    found = {n["cls"] for n in screens}
    missed = sorted({c.name for c in named} - found)
    if not screens or (len(named) >= 5 and len(missed) * 2 > len(named)):
        print(f"ВНИМАНИЕ: профиль распознал как экраны меньше половины классов с «экранными» именами в scope "
              f"(не распознаны: {len(missed)} из {len(named)}, например {', '.join(missed[:5])}).")
        print("Профиль, похоже, не подходит этой части проекта. Подбери его заново для этого scope: profile_tool.py detect --scope <путь>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
