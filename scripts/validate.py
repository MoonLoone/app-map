"""Prepare independent review tasks and collect reports without choosing an agent provider."""
import argparse
import hashlib
import json
from pathlib import Path

COMMON = """Ты независимый ревьюер карты мобильного приложения.
Работай только на чтение. Из артефактов используй только app-map.json и app-map.html
указанной сборки. Не читай startup.md, ответы пакетов, requests.review.json, историю
чатов, старые сборки или отчёты другого агента. Не меняй исходники и артефакты,
не запускай приложение/gradle/xcodebuild и не обращайся к сети через инструменты.
Сопоставляй карту с исходниками самостоятельно. Не считай отсутствие доказательств
доказательством отсутствия. Проверь, что HTML не содержит догадок и непроверенных
данных, включая скрытые. Первой строкой верни ровно APPROVED или CHANGES_REQUIRED, далее severity,
конкретный экран/переход/endpoint, источники файл:строка, требуемое исправление,
границы покрытия. Не воспроизводи исходники целиком."""
ROLES = {
    "navigation": """Ревью A: восстанови способы запуска, первый видимый и первый
интерактивный экран, условия выбора и пути от запуска до фичи; проверь фактические
переходы, контейнеры, переключение вкладок, диплинки и кнопку Назад.
Независимо перечисли все зарегистрированные способы обработки URI, включая
параллельные legacy/новые обработчики, fallback, DI, хостовые переходы и
внутренние источники. Сопоставь реестр с картой, URI/параметры и реальные
экраны, условия и внешнюю регистрацию. Проверь также контекстные экраны,
отдельные входы только по диплинку и пропущенные маршруты; отличай
непроверенное покрытие от отсутствия ссылок.""",
    "requests": """Ревью B: пройди от UI/инициализации/действия пользователя до
фактических сетевых вызовов; различай init, действие, предзагрузку, фон, кеш,
локальные чтения и DI-кандидатов. Проверяй условия и динамические URL.
Не считай декларацию эндпоинта доказательством вызова."""
}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory")
    ap.add_argument("--collect", action="store_true",
                    help="collect returned reports; does not establish agent independence")
    args = ap.parse_args()
    directory = Path(args.directory).resolve()
    files = [directory / "app-map.json", directory / "app-map.html"]
    if not all(p.is_file() for p in files):
        print("ERROR: build map first")
        return 2
    out = directory / "validation"
    out.mkdir(exist_ok=True)
    manifest = out / "review-session.json"
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    if not args.collect:
        if manifest.exists() or any((out / (name + suffix)).exists()
                                    for name in ROLES for suffix in (".md", ".task.md")):
            print("ERROR: archive previous review before preparing fresh tasks")
            return 2
        scope = ", ".join(json.loads(files[0].read_text(encoding="utf-8"))["meta"]["scope"])
        for name in ROLES:
            prompt = COMMON + "\n" + ROLES[name] + "\nScope: " + scope + "\nКарта: " + str(directory)
            (out / (name + ".task.md")).write_text(prompt, encoding="utf-8")
        manifest.write_text(json.dumps({"artifactHashes": hashes}, indent=2), encoding="utf-8")
        print("Tasks prepared; send each to a different fresh read-only agent:", out)
        return 0
    before = json.loads(manifest.read_text(encoding="utf-8"))["artifactHashes"]
    results = {}
    for name in ROLES:
        p = out / (name + ".md")
        lines = p.read_text(encoding="utf-8").strip().splitlines() if p.is_file() else []
        verdict = lines[0].strip().strip("#* ").strip() if lines else ""
        status = verdict if verdict in ("APPROVED", "CHANGES_REQUIRED") else ("INVALID_REPORT" if lines else "MISSING")
        results[name] = {"status": status, "report": str(p)}
    unchanged = before == hashes
    summary = {"artifactHashes": before, "snapshotUnchanged": unchanged, "reviews": results,
               "independence": "orchestrator_must_verify"}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if unchanged and all(x["status"] == "APPROVED" for x in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
