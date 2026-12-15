"""Prepare a provider-independent architecture research task."""
import argparse
import json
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
    parser.add_argument("--out", required=True)
    parser.add_argument("--collect", action="store_true",
                        help="record a report returned by a separate read-only agent")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = out / "architecture.md"
    task = out / "architecture.task.md"
    meta = out / "architecture.meta.json"

    def git(*args):
        try:
            result = subprocess.run(["git", *args], capture_output=True, text=True)
        except OSError:
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""

    snapshot = {"commit": git("rev-parse", "HEAD"), "branch": git("branch", "--show-current"),
                "scope": args.scope, "project": str(Path.cwd().resolve())}
    if args.collect:
        previous = json.loads(meta.read_text(encoding="utf-8"))
        if any(previous.get(k) != v for k, v in snapshot.items()):
            print("ERROR: checkout or scope changed")
            return 2
        if not report.is_file() or not report.read_text(encoding="utf-8").strip():
            print("ERROR: separate agent report missing")
            return 2
        snapshot["status"] = "report_received"
        meta.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Report received; agent independence must be verified by the orchestrator.")
        return 0
    if any(p.exists() for p in (report, task, meta)):
        print("ERROR: archive previous research before preparing a fresh task")
        return 2
    task.write_text(PROMPT + "\nScope: " + args.scope + "\nProject: " + snapshot["project"],
                    encoding="utf-8")
    snapshot["status"] = "pending"
    meta.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Task prepared:", task)
    print("Send to a fresh read-only agent; save its report to", report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
