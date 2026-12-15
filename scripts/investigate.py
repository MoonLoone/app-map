"""Discover application-wide navigation and network conventions in a fresh agent session."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

PROMPT = """Ты независимый исследователь архитектуры мобильного приложения. Это этап ДО
построения карты экранов. У тебя нет контекста основного агента. Исследуй текущее
приложение по production-исходникам, начиная с общих механизмов, затем проверь
примеры в указанном scope. Не читай предыдущие карты, build/app-map, ответы модели,
историю диалогов, отчёты других агентов или готовые выводы скилла. Не меняй файлы,
не запускай сборку, не обращайся к сети инструментами. Не анализируй секреты.

1. Навигация. Найди реальные точки запуска, выбор первого видимого/интерактивного
экрана, типы экранов и контейнеров, маршрутизаторы, API фич, вложенные стеки,
табы, диплинки, условия, операции forward/replace/clear/back, жизненный цикл
экранов и ViewModel. Для нестандартных абстракций проследи реализацию, а не имя.
Отдельно исследуй все пути обработки URI: системные входы, внутренние источники,
диспетчеры/facade, legacy и новые механизмы, порядок canHandle/fallback, DI,
таблицы маршрутов, хосты/табы, варианты сборки. Не останавливайся на первом
resolver. Для каждого механизма приведи источники, условия и ограничения.
2. Сеть. Найди реальные HTTP-транспорты, сервисы, обёртки, динамические URL и
DI-биндинги; отдели декларации адресов от выполнения запроса. Найди механизмы
предзагрузки, startup/auth, фоновых задач, кешей, обновления и чтения локальных
данных. Различай кто инициирует запрос и кто использует результат; условия
cache hit/miss, авторизации, тогглов и повторов; момент вызова относительно
создания и видимости UI, если это доказуемо.
3. Примеры. Для scope проследи минимум по одной реальной цепочке навигации и
сетевого вызова (либо объясни почему не доказано). Покажи как отличить ложное
срабатывание DI от вызова; где именно основному агенту искать подтверждения.
4. Дай правила анализа конкретного приложения: какие классы являются экранами,
как искать точки входа, как разрешать навигационные операции и реальные
запросы, где нужны дополнительные проверки. Не предлагай вносить код или regex
в профиль. Не строй итоговую карту и не присваивай статус независимого ревью.

Результат: Markdown по-русски с разделами «Контекст», «Навигация», «Сеть и данные»,
«Проверенные примеры», «Правила для основного агента», «Границы исследования».
Каждое существенное утверждение снабди ссылкой на относительный путь файла и
номер строки. Чётко отдели подтверждённое от неизвестного. Не выдавай
статический анализ за сетевой лог или фактическую последовательность кадров.
Не воспроизводи исходники целиком."""

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--out", required=True, help="output directory for architecture.md")
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if not shutil.which("codex"):
        print("ERROR: Codex CLI unavailable; architecture discovery not performed")
        return 2
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = out / "architecture.md"
    log = out / "architecture.log"
    if report.exists():
        print("ERROR: archive existing architecture.md before fresh discovery")
        return 2
    def git(*args):
        result = subprocess.run(["git", *args], capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else ""
    before = {"commit": git("rev-parse", "HEAD"), "branch": git("branch", "--show-current"), "scope": args.scope}
    prompt = PROMPT + "\nScope: " + args.scope
    command = ["codex", "exec", "--ephemeral", "--sandbox", "read-only", "--color", "never",
               "-c", 'approval_policy="never"', "--output-last-message", str(report), prompt]
    with log.open("w", encoding="utf-8") as fh:
        try:
            result = subprocess.run(command, stdout=fh, stderr=subprocess.STDOUT, timeout=args.timeout)
        except subprocess.TimeoutExpired:
            print("ERROR: architecture discovery timed out; see", log)
            return 2
    if result.returncode or not report.is_file() or not report.read_text(encoding="utf-8").strip():
        print("ERROR: architecture discovery did not produce a report; see", log)
        return 2
    if before["commit"] != git("rev-parse", "HEAD") or before["branch"] != git("branch", "--show-current"):
        print("ERROR: checkout changed during architecture discovery")
        return 2
    (out / "architecture.meta.json").write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Architecture discovery:", report)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
