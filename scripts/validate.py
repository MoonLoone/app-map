"""Run independent source reviews of the initial map in fresh Codex CLI sessions."""
import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

COMMON = """Ты независимый ревьюер карты мобильного приложения.
Работай только на чтение. Из артефактов используй только app-map.json и app-map.html
указанной сборки. Не читай startup.md, ответы пакетов, requests.review.json, историю
чатов, старые сборки или отчёты другого агента. Не меняй исходники и артефакты,
не запускай приложение/gradle/xcodebuild и не обращайся к сети через инструменты.
Сопоставляй карту с исходниками самостоятельно. Не считай отсутствие доказательств
доказательством отсутствия. Проверь, что HTML не содержит догадок и непроверенных
данных, включая скрытые. Верни по-русски APPROVED или CHANGES_REQUIRED, severity,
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

def run_review(name, directory, scope, timeout):
    report = directory / "validation" / (name + ".md")
    log = directory / "validation" / (name + ".log")
    prompt = COMMON + "\n" + ROLES[name] + "\nScope: " + scope + "\nКарта: " + str(directory)
    cmd = ["codex", "exec", "--ephemeral", "--sandbox", "read-only", "--color", "never",
           "-c", 'approval_policy="never"', "--output-last-message", str(report), prompt]
    with log.open("w", encoding="utf-8") as fh:
        try:
            proc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            return name, {"status":"TIMEOUT", "log":str(log)}
    if proc.returncode != 0 or not report.is_file():
        return name, {"status":"ERROR", "code":proc.returncode, "log":str(log)}
    text = report.read_text(encoding="utf-8").strip()
    import re
    verdict = re.search(r"\b(APPROVED|CHANGES_REQUIRED)\b", text)
    return name, {"status":verdict.group(1) if verdict else "INVALID_REPORT",
                  "report":str(report), "log":str(log)}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()
    if not shutil.which("codex"):
        print("ERROR: Codex CLI unavailable; independent review not performed")
        return 2
    directory = Path(args.directory).resolve()
    files = [directory / "app-map.json", directory / "app-map.html"]
    if not all(p.is_file() for p in files):
        print("ERROR: build map first")
        return 2
    out = directory / "validation"
    out.mkdir(exist_ok=True)
    # Avoid treating a previous report as the result of a new review.
    for name in ROLES:
        p = out / (name + ".md")
        if p.exists():
            print("ERROR: archive existing review reports before starting fresh validation")
            return 2
    def hashes():
        return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    before = hashes()
    scope = ", ".join(json.loads(files[0].read_text(encoding="utf-8"))["meta"]["scope"])
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        results = dict(executor.map(lambda name:run_review(name,directory,scope,args.timeout),ROLES))
    unchanged = before == hashes()
    summary = {"artifactHashes":before, "snapshotUnchanged":unchanged,"reviews":results}
    (out / "summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    return 0 if unchanged and all(x["status"] == "APPROVED" for x in results.values()) else 1

if __name__ == "__main__":
    raise SystemExit(main())
