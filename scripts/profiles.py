"""Профили app-map: загрузка, наследование (extends) и проверка.

Профиль описывает, как в конкретном мобильном проекте найти экраны, переходы, события, тогглы и запросы.
Готовые пресеты лежат в ../presets/*.json. Профиль проекта ссылается на них через "extends"
и добавляет своё. Словари сливаются, списки объединяются, остальные значения перекрываются.
"""

import json
import os
import re

import util

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRESETS_DIR = os.path.join(SKILL_DIR, "presets")
PROJECT_PROFILE = os.path.join(".gigacode", "app-map.profile.json")
GENERATED_PROFILE = os.path.join("build", "app-map", "profile.json")
NAV_TYPES = ("forward", "replace", "clear", "clear_to_root", "dialog", "tab", "provide", "back", "none")


class ProfileError(Exception):
    pass


def list_presets(include_abstract=False):
    out = []
    for fn in sorted(os.listdir(PRESETS_DIR)):
        if not fn.endswith(".json"):
            continue
        with open(os.path.join(PRESETS_DIR, fn), encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("abstract") and not include_abstract:
            continue
        out.append(data)
    return out


def merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        res = dict(base)
        for k, v in over.items():
            res[k] = merge(base[k], v) if k in base else v
        return res
    if isinstance(base, list) and isinstance(over, list):
        res = list(base)
        for x in over:
            if x not in res:
                res.append(x)
        return res
    return over


def load_preset(name):
    path = os.path.join(PRESETS_DIR, name + ".json")
    if not os.path.isfile(path):
        names = ", ".join(p["id"] for p in list_presets())
        raise ProfileError(f"пресет «{name}» не найден. Доступны: {names}")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def resolve(data, seen=None):
    seen = set(seen or ())
    parents = data.get("extends") or []
    if isinstance(parents, str):
        parents = [parents]
    res = {}
    for p in parents:
        if p in seen:
            raise ProfileError(f"циклическое наследование профилей: {p}")
        res = merge(res, resolve(load_preset(p), seen | {p}))
    own = {k: v for k, v in data.items() if k not in ("extends", "abstract")}
    res = merge(res, own)
    res["chain"] = [*(res.get("chain") or []), data.get("id", "project")]
    return res


def find_profile_file(root, explicit=None):
    if explicit:
        return explicit
    for rel in (PROJECT_PROFILE, GENERATED_PROFILE):
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            return p
    return None


def load(root, profile_path=None, preset=None):
    """Возвращает (профиль, откуда взят)."""
    if preset:
        data = load_preset(preset)
        src = f"пресет {preset}"
    else:
        path = find_profile_file(root, profile_path)
        if not path:
            raise ProfileError(
                "профиль проекта не найден. Сначала выполни: python3 .gigacode/skills/app-map/scripts/profile_tool.py detect")
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            raise ProfileError(f"не удалось прочитать профиль {path}: {e}")
        src = util.relpath(path, root)
    prof = resolve(data)
    errors = validate(prof)
    if errors:
        raise ProfileError("ошибки в профиле:\n  - " + "\n  - ".join(errors))
    return prof, src


def _regexes(prof):
    nav = prof.get("navigation") or {}
    yield "screens.exclude_name_regex", (prof.get("screens") or {}).get("exclude_name_regex")
    nc = (prof.get("screens") or {}).get("name_conforms") or {}
    yield "screens.name_conforms.name_regex", nc.get("name_regex")
    for i, rx in enumerate((prof.get("viewmodel") or {}).get("patterns") or []):
        yield f"viewmodel.patterns[{i}]", rx
    for i, m in enumerate(nav.get("markers") or []):
        yield f"navigation.markers[{i}]", m[0] if isinstance(m, list) and m else None
    for i, m in enumerate(nav.get("class_ref_patterns") or []):
        yield f"navigation.class_ref_patterns[{i}]", (m[0].replace("{SCREEN}", "X") if isinstance(m, list) and m else None)
    ent = prof.get("entries") or {}
    yield "entries.deeplink_class_regex", ent.get("deeplink_class_regex")
    yield "entries.deeplink_branch_regex", ent.get("deeplink_branch_regex")
    an = prof.get("analytics") or {}
    for key in ("send_regex", "name_arg_regex"):
        for i, rx in enumerate(an.get(key) or []):
            yield f"analytics.{key}[{i}]", rx
    tg = prof.get("toggles") or {}
    for i, rx in enumerate(tg.get("call_regex") or []):
        yield f"toggles.call_regex[{i}]", rx
    dl = tg.get("delegate") or {}
    yield "toggles.delegate.regex", dl.get("regex")
    yield "toggles.delegate.prop_regex", dl.get("prop_regex")
    net = prof.get("network") or {}
    for i, rx in enumerate(net.get("endpoint_regex") or []):
        yield f"network.endpoint_regex[{i}]", rx
    yield "network.request_types_regex", net.get("request_types_regex")
    yield "modules.feature_regex", (prof.get("modules") or {}).get("feature_regex")
    for i, v in enumerate(prof.get("version") or []):
        yield f"version[{i}].regex", v.get("regex") if isinstance(v, dict) else None


def validate(prof):
    errors = []
    if prof.get("platform") not in ("android", "ios"):
        errors.append("platform должен быть android или ios (скилл только для мобильных приложений)")
    langs = prof.get("languages") or []
    if not langs or any(l not in ("kotlin", "java", "swift") for l in langs):
        errors.append("languages: допустимы kotlin, java, swift")
    for where, rx in _regexes(prof):
        if rx is None:
            continue
        try:
            re.compile(rx)
        except re.error as e:
            errors.append(f"{where}: неверное регулярное выражение ({e})")
    for i, m in enumerate((prof.get("navigation") or {}).get("markers") or []):
        if not (isinstance(m, list) and len(m) == 2 and m[1] in NAV_TYPES):
            errors.append(f"navigation.markers[{i}]: нужен [regex, тип], тип из {', '.join(NAV_TYPES)}")
    for i, rx in enumerate((prof.get("network") or {}).get("endpoint_regex") or []):
        if "(?P<ep>" not in rx:
            errors.append(f"network.endpoint_regex[{i}]: нужна группа (?P<ep>...)")
    for k, v in ((prof.get("screens") or {}).get("base_classes") or {}).items():
        if v not in ("screen", "dialog"):
            errors.append(f"screens.base_classes.{k}: значение screen или dialog")
    return errors
