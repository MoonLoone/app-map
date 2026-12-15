"""Индекс исходников проекта: файлы, классы, константы. Языки: Kotlin, Java, Swift.

Разбор упрощённый (регулярные выражения поверх кода без комментариев), без компилятора.
Используется скриптами scan.py и profile_tool.py.
"""

import os
import re

LANG_EXT = {"kotlin": (".kt",), "java": (".java",), "swift": (".swift",)}
EXT_LANG = {ext: lang for lang, exts in LANG_EXT.items() for ext in exts}
FENCE = {"kotlin": "kotlin", "java": "java", "swift": "swift"}

DEFAULT_SKIP_DIRS = ["build", ".git", ".gradle", ".idea", ".kotlin", "node_modules", ".gigacode", "Pods",
                     "Carthage", "DerivedData", ".build", ".swiftpm", "fastlane", "vendor"]
DEFAULT_SKIP_PARTS = ["/src/test/", "/src/androidTest/", "/src/testFixtures/", "/src/sharedTest/",
                      "Tests/", "UITests/", "/Preview Content/"]


COMMENT_TOKEN = re.compile(
    r'"""[\s\S]*?(?:"""|\Z)'
    r'|"(?:\\[\s\S]|\\\Z|[^"\\\n])*(?:"|\n|\Z)'
    r"|'(?:\\[\s\S]|\\\Z|[^'\\\n])*(?:'|\n|\Z)"
    r"|//[^\n]*"
    r"|/\*[\s\S]*?(?:\*/|\Z)")


def _comment_sub(m):
    s = m.group(0)
    if s.startswith("//"):
        return ""
    if s.startswith("/*"):
        return "\n" * s.count("\n")
    return s


def strip_comments(src):
    """Убирает комментарии, сохраняя строки, их номера и содержимое строковых литералов."""
    return COMMENT_TOKEN.sub(_comment_sub, src)


def _balanced(text, i, open_ch, close_ch):
    """Возвращает индекс после парной закрывающей скобки, начиная с text[i] == open_ch."""
    depth = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = text.find('"', i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def balanced(text, i, open_ch, close_ch):
    return _balanced(text, i, open_ch, close_ch)


def _split_top(text, sep=","):
    parts, depth, cur = [], 0, []
    for c in text:
        if c in "(<[{":
            depth += 1
        elif c in ")>]}":
            depth -= 1
        if c == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    if cur:
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


class SourceFile:
    def __init__(self, root, rel, lang):
        self.rel = rel
        self.lang = lang
        with open(os.path.join(root, rel), encoding="utf-8", errors="ignore") as f:
            self.raw = f.read()
        self.code = strip_comments(self.raw)
        self.lines = self.raw.split("\n")
        self.package = ""
        self.imports = {}
        if lang in ("kotlin", "java"):
            m = re.search(r"^\s*package\s+([\w.]+)", self.code, re.M)
            self.package = m.group(1) if m else ""
            self.imports = dict(
                (m.group(2) or m.group(1).split(".")[-1], m.group(1))
                for m in re.finditer(r"^\s*import\s+(?:static\s+)?([\w.]+)(?:\s+as\s+(\w+))?", self.code, re.M)
            )
        self.wildcards = set(m.group(1) for m in re.finditer(r"^\s*import\s+([\w.]+)\.\*", self.code, re.M)) \
            if lang in ("kotlin", "java") else set()
        self.module = ""
        self.feature = ""
        self._line_starts = [0]
        for m in re.finditer("\n", self.code):
            self._line_starts.append(m.end())

    def line_of(self, pos):
        lo, hi = 0, len(self._line_starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._line_starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    def pos_of_line(self, line):
        return self._line_starts[max(0, min(line, len(self._line_starts)) - 1)]

    def snippet(self, line, before=8, after=8):
        a = max(1, line - before)
        b = min(len(self.lines), line + after)
        return "\n".join(f"{i:>5}| {self.lines[i - 1]}" for i in range(a, b + 1))


class SrcClass:
    def __init__(self, f, name, kind, abstract, pos, header_end, params, parents):
        self.file = f
        self.name = name
        self.kind = kind
        self.abstract = abstract
        self.fq = f"{f.package}.{name}" if f.package else name
        self.pos = pos
        self.line = f.line_of(pos)
        self.header_end = header_end
        self.params = params
        self.parents = parents
        self.body_start = None
        self.body_end = None
        self.primary = None

    def __repr__(self):
        return f"SrcClass({self.fq})"


# ---------- Kotlin ----------

KT_DECL_RE = re.compile(
    r"(?P<mods>(?:\b(?:public|internal|private|protected|abstract|open|sealed|data|inner|enum|annotation|value|fun|expect|actual)\s+)*)"
    r"\b(?P<kind>class|interface|object)\s+(?P<name>[A-Z]\w*)"
)
KT_PARAM_RE = re.compile(
    r"(?:@\w+(?:\([^)]*\))?\s*)*(?:(?:private|internal|public|protected|override|open)\s+)*(?:(?:val|var)\s+)?(\w+)\s*:\s*([\w.]+)")


def parse_kotlin(f):
    code = f.code
    result = []
    for m in KT_DECL_RE.finditer(code):
        if "fun" in m.group("mods").split():
            continue
        i = m.end()
        n = len(code)
        while i < n and code[i] in " \t":
            i += 1
        if i < n and code[i] == "<":
            i = _balanced(code, i, "<", ">")
        j = i
        while j < n and code[j] in " \t\n":
            j += 1
        ann = re.match(r"(?:(?:@\w+(?:\([^)]*\))?|private|internal|public|protected)\s+)*constructor\s*", code[j:])
        if ann:
            j += ann.end()
        params = []
        if j < n and code[j] == "(":
            k = _balanced(code, j, "(", ")")
            for p in _split_top(code[j + 1:k - 1]):
                pm = KT_PARAM_RE.match(p.strip())
                if pm:
                    params.append((pm.group(1), pm.group(2).split(".")[-1]))
            i = k
        else:
            i = j if ann else i
        parents = []
        k = i
        while k < n and code[k] in " \t\n":
            k += 1
        if k < n and code[k] == ":":
            end = k + 1
            depth = 0
            while end < n:
                c = code[end]
                if c in "(<":
                    depth += 1
                elif c in ")>":
                    depth -= 1
                elif depth == 0 and (c == "{" or (c == "\n" and not code[end - 1] in ",:" and not re.match(r"\s*,", code[end + 1:end + 40]))):
                    break
                end += 1
            for p in _split_top(code[k + 1:end]):
                pm = re.match(r"([\w.]+)", p)
                if pm:
                    parents.append(pm.group(1).split(".")[-1])
            i = end
        mods = m.group("mods")
        kind = m.group("kind")
        abstract = bool(re.search(r"\b(abstract|sealed)\b", mods)) or kind == "interface"
        cls = SrcClass(f, m.group("name"), kind, abstract, m.start("kind"), i, params, parents)
        k = i
        while k < n and code[k] in " \t\n":
            k += 1
        if k < n and code[k] == "{":
            cls.body_start = k
            cls.body_end = _balanced(code, k, "{", "}")
            for rx in KT_BODY_PROP_RES:
                for pm in rx.finditer(code, cls.body_start, cls.body_end):
                    cls.params.append((pm.group(1), pm.group(2).split(".")[-1]))
        result.append(cls)
    return result


KT_BODY_PROP_RES = [
    re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:(?:private|internal|protected|public)\s+)?lateinit\s+var\s+(\w+)\s*:\s*([\w.]+)", re.M),
    re.compile(r"^\s*(?:(?:private|internal|protected|public)\s+)?va[lr]\s+(\w+)\s*:\s*([\w.]+)\s+by\s+(?:inject|viewModel|activityViewModels|viewModels|koinViewModel)\b", re.M),
    re.compile(r"^\s*(?:(?:private|internal|protected|public)\s+)?va[lr]\s+(\w+)\s+by\s+(?:inject|viewModel|activityViewModels|viewModels|koinViewModel)\s*<\s*([\w.]+)", re.M),
]


# ---------- Java ----------

JAVA_DECL_RE = re.compile(
    r"(?P<mods>(?:\b(?:public|private|protected|static|final|abstract|sealed|non-sealed|strictfp)\s+)*)"
    r"\b(?P<kind>class|interface|enum|record)\s+(?P<name>[A-Z]\w*)"
)
JAVA_FIELD_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s*)*(?:(?:private|protected|public|final|static|transient|volatile)\s+)+([A-Z][\w.]*)(?:<[^;=]*>)?\s+(\w+)\s*[;=]",
    re.M)


def parse_java(f):
    code = f.code
    result = []
    for m in JAVA_DECL_RE.finditer(code):
        i = m.end()
        n = len(code)
        if i < n and code[i] == "<":
            i = _balanced(code, i, "<", ">")
        brace = code.find("{", i)
        if brace < 0:
            continue
        header = code[i:brace]
        parents = []
        for kw in ("extends", "implements"):
            hm = re.search(r"\b" + kw + r"\b(.*?)(?:\bimplements\b|$)", header, re.S)
            if hm:
                for p in _split_top(hm.group(1)):
                    pm = re.match(r"([\w.]+)", p)
                    if pm:
                        parents.append(pm.group(1).split(".")[-1])
        kind = "interface" if m.group("kind") == "interface" else "class"
        abstract = "abstract" in m.group("mods") or kind == "interface"
        cls = SrcClass(f, m.group("name"), kind, abstract, m.start("kind"), brace, [], parents)
        cls.body_start = brace
        cls.body_end = _balanced(code, brace, "{", "}")
        body = code[cls.body_start:cls.body_end]
        params = [(fm.group(2), fm.group(1).split(".")[-1]) for fm in JAVA_FIELD_RE.finditer(body)]
        cm = re.search(r"\b" + re.escape(cls.name) + r"\s*\(([^)]*)\)\s*\{", body)
        if cm:
            for p in _split_top(cm.group(1)):
                pm = re.match(r"(?:@\w+\s+)*(?:final\s+)?([A-Z][\w.]*)(?:<.*>)?\s+(\w+)$", p.strip())
                if pm:
                    params.append((pm.group(2), pm.group(1).split(".")[-1]))
        cls.params = params
        result.append(cls)
    return result


# ---------- Swift ----------

SWIFT_DECL_RE = re.compile(
    r"(?P<mods>(?:(?:@\w+(?:\([^)]*\))?|public|private|fileprivate|internal|open|final|indirect)\s+)*)"
    r"\b(?P<kind>class|struct|enum|protocol|actor|extension)\s+(?P<name>[A-Z][\w.]*)"
)
SWIFT_PROP_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:private|fileprivate|public|internal|open|weak|unowned|lazy|static|final|override)(?:\(set\))?\s+)*"
    r"(?:let|var)\s+(\w+)\s*(?::\s*([\w.]+))?(?:[^=\n{]*=\s*([A-Z]\w*)\s*\()?",
    re.M)
SWIFT_INIT_RE = re.compile(r"\binit\s*\(([^)]*)\)")


def parse_swift(f):
    code = f.code
    result = []
    for m in SWIFT_DECL_RE.finditer(code):
        i = m.end()
        n = len(code)
        if i < n and code[i] == "<":
            i = _balanced(code, i, "<", ">")
        brace = code.find("{", i)
        if brace < 0:
            continue
        header = code[i:brace]
        if "\n\n" in header or ";" in header:
            continue
        header = re.split(r"\bwhere\b", header)[0]
        parents = []
        hm = re.match(r"\s*:(.*)", header, re.S)
        if hm:
            for p in _split_top(hm.group(1)):
                pm = re.match(r"(?:@\w+\s+)?([\w.]+)", p)
                if pm:
                    parents.append(pm.group(1).split(".")[-1])
        kind = m.group("kind")
        name = m.group("name").split(".")[-1]
        cls = SrcClass(f, name, "interface" if kind == "protocol" else kind, kind == "protocol",
                       m.start("kind"), brace, [], parents)
        cls.body_start = brace
        cls.body_end = _balanced(code, brace, "{", "}")
        body = code[cls.body_start:cls.body_end]
        params = []
        for pm in SWIFT_PROP_RE.finditer(body):
            t = pm.group(2) or pm.group(3)
            if t:
                params.append((pm.group(1), t.split(".")[-1]))
        for im in SWIFT_INIT_RE.finditer(body):
            for p in _split_top(im.group(1)):
                pm = re.match(r"(?:\w+\s+)?(\w+)\s*:\s*(?:@\w+\s+)?([\w.]+)", p)
                if pm:
                    params.append((pm.group(1), pm.group(2).split(".")[-1]))
        cls.params = params
        result.append(cls)
    return result


PARSERS = {"kotlin": parse_kotlin, "java": parse_java, "swift": parse_swift}

MEMBER_RE = {
    "kotlin": re.compile(
        r"^(\s*)(?:(?:override|private|internal|public|protected|suspend|inline|open|final)\s+)*(fun|val|var)\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?(\w+)"),
    "java": re.compile(
        r"^(\s*)(?:(?:public|private|protected|static|final|synchronized|abstract|default)\s+)*(?:<[^>]+>\s+)?"
        r"(?!return\b|new\b|else\b|throw\b)([\w.<>\[\]]+)\s+(\w+)\s*\("),
    "swift": re.compile(
        r"^(\s*)(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|private|fileprivate|internal|open|override|static|final|mutating|nonmutating|class|lazy|weak|convenience|required)\s+)*"
        r"(func|var|let|init|subscript)\b\s*(\w*)"),
}
MEMBER_KIND = {"fun": "fun", "val": "val", "var": "val", "let": "val", "func": "fun", "init": "fun", "subscript": "fun"}

CONST_RE = {
    "kotlin": re.compile(r"\bconst\s+val\s+(\w+)\s*(?::\s*String)?\s*=\s*\"((?:[^\"\\]|\\.)*)\""),
    "java": re.compile(r"\bstatic\s+final\s+String\s+(\w+)\s*=\s*\"((?:[^\"\\]|\\.)*)\""),
    "swift": re.compile(r"\bstatic\s+(?:let|var)\s+(\w+)\s*(?::\s*String)?\s*=\s*\"((?:[^\"\\]|\\.)*)\""),
}


class Index:
    def __init__(self, root, languages, modules_cfg=None, skip_dirs=None, skip_parts=None, scope_paths=None):
        self.root = root
        self.languages = languages
        self.modules_cfg = modules_cfg or {}
        self.skip_dirs = set(DEFAULT_SKIP_DIRS) | set(skip_dirs or [])
        self.skip_parts = list(DEFAULT_SKIP_PARTS) + list(skip_parts or [])
        self.files = {}
        self.classes = {}
        self.consts = {}
        self.module_dirs = set()
        exts = tuple(e for l in languages for e in LANG_EXT[l])
        for rel in self.iter_files(exts):
            try:
                f = SourceFile(root, rel, EXT_LANG[os.path.splitext(rel)[1]])
            except OSError:
                continue
            f.module = self.module_of(rel)
            f.feature = self.feature_of(rel, f.module)
            self.files[rel] = f
            f.classes = PARSERS[f.lang](f)
            for c in f.classes:
                if c.kind != "extension":
                    self.classes.setdefault(c.name, []).append(c)
            for m in CONST_RE[f.lang].finditer(f.code):
                self.consts.setdefault(m.group(1), []).append((f, m.group(2)))
        for f in self.files.values():
            for c in f.classes:
                if c.kind == "extension":
                    prim = self.resolve(c.name, f)
                    if prim is not None:
                        c.primary = prim
                        prim.parents.extend(p for p in c.parents if p not in prim.parents)
                        prim.params.extend(c.params)
        self.implementers = {}
        for lst in self.classes.values():
            for c in lst:
                for p in c.parents:
                    self.implementers.setdefault(p, []).append(c)

    def iter_files(self, exts):
        root = self.root
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in self.skip_dirs and not x.startswith("."))
            rel_dir = os.path.relpath(d, root).replace(os.sep, "/")
            probe = "/" + ("" if rel_dir == "." else rel_dir + "/")
            if any(s in probe for s in self.skip_parts):
                continue
            if any(x in files for x in ("build.gradle", "build.gradle.kts", "Package.swift")) and rel_dir != ".":
                self.module_dirs.add(rel_dir)
            for fn in files:
                if fn.endswith(exts):
                    yield os.path.normpath(os.path.join(rel_dir, fn)).replace(os.sep, "/")

    def module_of(self, rel):
        i = rel.find("/src/")
        if i >= 0:
            return rel[:i]
        m = re.match(r"^(.*?Sources/[^/]+)/", rel)
        if m:
            return m.group(1)
        d = os.path.dirname(rel)
        while d:
            if d in self.module_dirs:
                return d
            d = os.path.dirname(d)
        return self.heuristic_feature(rel)

    def heuristic_feature(self, rel):
        parts = rel.split("/")[:-1]
        for i, p in enumerate(parts):
            if p.lower() in ("features", "feature", "modules", "module", "scenes", "screens", "flows", "presentation"):
                if i + 1 < len(parts):
                    return "/".join(parts[:i + 2])
        depth = int(self.modules_cfg.get("feature_depth", 2))
        return "/".join(parts[:depth]) if parts else "."

    def feature_of(self, rel, module):
        rx = self.modules_cfg.get("feature_regex")
        if rx:
            m = re.match(rx, module) or re.match(rx, rel)
            if m:
                return m.group(1)
        parts = module.split("/")
        if len(parts) > 1 and re.match(r"(?i)^(?:.*[-_])?(impl|api|public|internal|ui|presentation)$", parts[-1]):
            return "/".join(parts[:-1])
        return module

    ambiguous = None

    def resolve(self, name, f):
        """Ищет класс по простому имени с учётом импортов и пакета файла."""
        if self.ambiguous is None:
            self.ambiguous = {}
        lst = self.classes.get(name)
        if not lst:
            return None
        if len(lst) == 1:
            return lst[0]
        prim = [c for c in lst if c.kind != "extension"]
        if len(prim) == 1:
            return prim[0]
        lst = prim or lst
        fq = f.imports.get(name)
        if fq:
            for c in lst:
                if c.fq == fq:
                    return c
        if f.package:
            for c in lst:
                if c.file.package == f.package:
                    return c
        wild = [c for c in lst if c.file.package and c.file.package in f.wildcards]
        if len(wild) == 1:
            return wild[0]
        same = [c for c in lst if c.file.module == f.module]
        if len(same) == 1:
            return same[0]
        # Несколько классов с таким именем, и ни импорт, ни пакет, ни модуль не указывают на один из них:
        # не угадываем (иначе переход уходит на чужой экран), место попадает в «неоднозначные».
        self.ambiguous[name] = self.ambiguous.get(name, 0) + 1
        return None

    def const_value(self, name, f):
        lst = self.consts.get(name)
        if not lst:
            return None
        for cf, v in lst:
            if cf is f:
                return v
        for cf, v in lst:
            if cf.module == f.module:
                return v
        for cf, v in lst:
            if cf.feature == f.feature:
                return v
        if len(set(v for _, v in lst)) == 1:
            return lst[0][1]
        return None

    def ancestors(self, cls, depth=0):
        if depth > 12:
            return []
        out = []
        for p in cls.parents:
            out.append(p)
            pc = self.resolve(p, cls.file)
            if pc is not None and pc is not cls:
                out.extend(self.ancestors(pc, depth + 1))
        return out

    def enclosing_member(self, f, line):
        """Вид ('fun'/'val'), имя и строка начала функции или свойства, внутри которого находится строка."""
        lines = f.code.split("\n")
        if line - 1 >= len(lines):
            return None, None, None
        target_indent = len(lines[line - 1]) - len(lines[line - 1].lstrip())
        rx = MEMBER_RE[f.lang]
        for i in range(line - 1, -1, -1):
            m = rx.match(lines[i])
            if m and (len(m.group(1)) < target_indent or i == line - 1):
                kind = m.group(2)
                if f.lang == "java":
                    return "fun", m.group(3), i + 1
                if MEMBER_KIND.get(kind) == "val" and not self.is_member_level(f, i + 1):
                    continue
                return MEMBER_KIND.get(kind, "fun"), (m.group(3) or kind), i + 1
        return None, None, None

    def is_member_level(self, f, line):
        """Объявление на строке line лежит прямо в теле класса или на верхнем уровне файла (не локальная переменная)."""
        pos = f.pos_of_line(line)
        owner = None
        for c in f.classes:
            if c.body_start is not None and c.body_start <= pos < c.body_end:
                if owner is None or c.body_start > owner.body_start:
                    owner = c
        start = owner.body_start + 1 if owner is not None else 0
        seg = f.code[start:pos]
        depth = 0
        for ch in seg:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
        return depth <= 0
