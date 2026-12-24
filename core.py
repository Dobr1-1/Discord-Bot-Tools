from __future__ import annotations

import ast
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

COMMAND_DECORATOR_MARKERS = (
    ".tree.command", ".command", "app_commands.command", "commands.command",
    "slash_command", "hybrid_command", "bot.command", "bot.hybrid_command",
)
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_PY_FILES = 200


@dataclass
class FileAnalysis:
    path: str
    commands: list[str] = field(default_factory=list)
    inactive_commands: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)
    score: int = 100
    syntax_ok: bool = True
    checks: dict = field(default_factory=dict)


def _decorator_text(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _is_command_decorator(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in COMMAND_DECORATOR_MARKERS)


def _is_explicitly_disabled(decorators: list[str]) -> bool:
    for item in decorators:
        lowered = item.lower().replace(" ", "")
        if "disabled" in lowered or "enabled=false" in lowered or "active=false" in lowered:
            return True
    return False


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _add_finding(result: FileAnalysis, severity: str, category: str, message: str, recommendation: str, deduction: int) -> None:
    # De-duplicate repeated findings of the same kind within one file.
    if any(x["message"] == message for x in result.findings):
        return
    result.findings.append({"severity": severity, "category": category, "message": message, "recommendation": recommendation})
    result.issues.append(message)
    if recommendation and recommendation not in result.recommendations:
        result.recommendations.append(recommendation)
    result.score = max(1, result.score - deduction)


def _is_stub_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        if isinstance(body[0].value.value, str):
            body = body[1:]
    return not body or all(
        isinstance(item, ast.Pass)
        or (isinstance(item, ast.Expr) and isinstance(item.value, ast.Constant) and isinstance(item.value.value, str))
        for item in body
    )


def analyze_python_text(source: str, path: str = "<memory>") -> FileAnalysis:
    result = FileAnalysis(path=path)
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        result.syntax_ok = False
        result.score = 1
        _add_finding(result, "critical", "Синтаксис", f"Синтаксическая ошибка: строка {exc.lineno or '?'} — {exc.msg}", "Исправь синтаксис Python: пока файл не может быть импортирован или запущен.", 0)
        return result

    result.checks["syntax"] = True
    decorators_found = 0
    imported_modules: set[str] = set()
    calls: list[ast.Call] = []
    attrs: set[str] = set()
    strings: list[str] = []
    command_nodes: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    has_main_guard = False

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            calls.append(node)
        elif isinstance(node, ast.Attribute):
            attrs.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            strings.append(node.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            decorator_texts = [_decorator_text(d) for d in node.decorator_list]
            if any(_is_command_decorator(d) for d in decorator_texts):
                decorators_found += 1
                command_nodes.append(node)
                if node.name not in result.commands:
                    result.commands.append(node.name)
                if (_is_explicitly_disabled(decorator_texts) or _is_stub_function(node)) and node.name not in result.inactive_commands:
                    result.inactive_commands.append(node.name)
        elif isinstance(node, ast.If):
            try:
                if ast.unparse(node.test).replace(" ", "") == "__name__=='__main__'":
                    has_main_guard = True
            except Exception:
                pass

    # Security: hardcoded Discord token or obvious secret literal.
    token_pattern = re.compile(r"(?:mfa\.[A-Za-z0-9_-]{20,}|[A-Za-z0-9_-]{23,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,})")
    if token_pattern.search(source):
        _add_finding(result, "critical", "Безопасность", "Похоже, в исходнике записан Discord-токен.", "Немедленно сбрось этот токен в Developer Portal и храни новый в переменной окружения DISCORD_TOKEN.", 85)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            for target in targets:
                try:
                    target_name = ast.unparse(target).upper()
                except Exception:
                    target_name = ""
                if any(key in target_name for key in ("TOKEN", "SECRET", "PASSWORD", "API_KEY")) and isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value.strip():
                    if not token_pattern.fullmatch(value.value.strip()):
                        _add_finding(result, "high", "Безопасность", f"В переменную {target_name} записан секрет прямо в коде.", "Перенеси секрет в Environment Variables и получай его через os.getenv().", 18)

    call_names = [_call_name(call) for call in calls]
    for call, name in zip(calls, call_names):
        lowered_name = name.lower()
        if lowered_name in {"eval", "exec"}:
            _add_finding(result, "high", "Безопасность", f"Используется потенциально опасный вызов {name}().", "Избегай eval/exec для данных пользователей; используй явный разбор допустимых значений.", 14)
        if lowered_name in {"os.system", "subprocess.call", "subprocess.run", "subprocess.popen"} and any(kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True for kw in call.keywords):
            _add_finding(result, "high", "Безопасность", "Запуск системной команды с shell=True может привести к command injection.", "Не передавай пользовательский ввод в shell; передавай аргументы списком и отключи shell.", 18)
        if lowered_name in {"pickle.load", "pickle.loads"}:
            _add_finding(result, "high", "Безопасность", "Используется pickle для загрузки данных.", "Не загружай pickle-файлы из недоверенных источников; используй JSON или другой безопасный формат.", 15)
        if lowered_name == "yaml.load":
            safe_loader = any(kw.arg == "Loader" and "SafeLoader" in _call_name(kw.value) for kw in call.keywords)
            if not safe_loader:
                _add_finding(result, "high", "Безопасность", "yaml.load вызван без явного SafeLoader.", "Используй yaml.safe_load() или yaml.load(..., Loader=yaml.SafeLoader).", 14)
        if lowered_name.startswith(("requests.", "httpx.")) and any(kw.arg == "verify" and isinstance(kw.value, ast.Constant) and kw.value.value is False for kw in call.keywords):
            _add_finding(result, "high", "Безопасность", "Отключена проверка TLS-сертификата (verify=False).", "Включи проверку сертификатов HTTPS; не отключай TLS-валидацию.", 18)

    uses_env = any(name in imported_modules for name in ("os", "dotenv")) and ("getenv" in attrs or "environ" in attrs or "load_dotenv" in attrs)
    if token_pattern.search(source):
        pass
    elif not uses_env:
        _add_finding(result, "medium", "Конфигурация", "Не найдено явного чтения настроек из переменных окружения.", "Храни токен и настройки отдельно от кода, например через os.getenv('DISCORD_TOKEN').", 7)

    lowered = source.lower()
    uses_interaction = "interaction." in lowered or "app_commands" in imported_modules or "app_commands" in lowered
    has_error_handler = any(marker in lowered for marker in ("on_command_error", "tree.error", "on_error", "app_command_error", "on_application_command_error"))
    if not has_error_handler:
        _add_finding(result, "medium", "Обработка ошибок", "Не найден общий обработчик ошибок Discord-команд.", "Добавь обработчики on_command_error и app_commands.CommandTree.error, чтобы ошибки не оставались незамеченными.", 7)

    if not any(isinstance(n, ast.Try) for n in ast.walk(tree)):
        _add_finding(result, "medium", "Обработка ошибок", "Не обнаружены блоки try/except.", "Добавь обработку сетевых ошибок, тайм-аутов, файлов и базы данных.", 6)

    # Interaction response timing: flag only command bodies that await network/sleep-like work before replying.
    for command in command_nodes:
        command_source = ast.get_source_segment(source, command) or ""
        command_lower = command_source.lower()
        long_ops = any(x in command_lower for x in ("requests.", "aiohttp", "asyncio.sleep", "await bot.fetch", "await channel.fetch", "await member.fetch"))
        responds = any(x in command_lower for x in ("response.send_message", "response.edit_message", "followup.send", "response.defer"))
        deferred = ".defer(" in command_lower or "defer(" in command_lower
        if long_ops and responds and not deferred:
            _add_finding(result, "medium", "Discord interactions", f"Команда {command.name} может выполнять долгую операцию без defer().", "Перед долгой операцией вызови await interaction.response.defer(), после неё отправь followup.", 6)

    uses_guild = any(x in attrs for x in ("guild", "members")) and ("interaction.guild" in lowered or "ctx.guild" in lowered)
    has_guild_guard = "guild_only" in lowered or "guild is none" in lowered or "guild is not none" in lowered
    if uses_guild and not has_guild_guard:
        _add_finding(result, "medium", "Discord interactions", "Есть обращения к guild без очевидной проверки запуска в личных сообщениях.", "Для серверных команд используй @app_commands.guild_only() или проверяй interaction.guild is None.", 6)

    privileged_patterns = [
        (("member_join", "member_remove", "guild.members", "fetch_members"), "members", "SERVER MEMBERS INTENT"),
        (("message.content", "on_message", "process_commands"), "message_content", "MESSAGE CONTENT INTENT"),
        (("on_presence_update", "member.activities", "member.status"), "presences", "PRESENCE INTENT"),
    ]
    for needles, attr, portal_name in privileged_patterns:
        if any(needle in lowered for needle in needles):
            intent_enabled = re.search(rf"intents\.{attr}\s*=\s*True", source, re.IGNORECASE)
            intent_none = re.search(rf"intents\.{attr}\s*=\s*False", source, re.IGNORECASE)
            if intent_none:
                _add_finding(result, "high", "Discord intents", f"Код использует {attr}, но явно отключает этот intent.", f"Включи intents.{attr} = True и соответствующий {portal_name} в Developer Portal, если функция нужна.", 14)
            elif not intent_enabled:
                _add_finding(result, "medium", "Discord intents", f"Возможен недостающий privileged intent: {portal_name}.", f"Проверь, нужен ли intents.{attr} = True и включён ли {portal_name} в Developer Portal.", 7)

    if ("app_commands" in lowered or ".tree.command" in lowered) and ".tree.sync(" not in lowered:
        _add_finding(result, "medium", "Discord commands", "Не найден явный вызов синхронизации slash-команд.", "Проверь синхронизацию CommandTree при запуске бота (обычно setup_hook и await tree.sync()).", 5)

    if not result.commands:
        _add_finding(result, "low", "Discord commands", "Не удалось найти декораторы команд, поддерживаемые анализатором.", "Проверь формат команд или выбери Python-файлы с декораторами discord.py.", 3)

    if any("bot.run(" in name or name.endswith(".run") for name in call_names) and not has_main_guard:
        _add_finding(result, "low", "Структура проекта", "Не найден стандартный блок запуска if __name__ == '__main__'.", "Для защиты от случайного запуска при импорте оберни bot.run(...) в main guard.", 3)

    if "sqlite3" in imported_modules and not any(isinstance(n, ast.With) for n in ast.walk(tree)):
        _add_finding(result, "low", "База данных", "SQLite используется без обнаруженного контекстного менеджера with.", "Используй with sqlite3.connect(...) as connection или гарантированно закрывай соединение.", 2)

    result.checks.update({
        "commands_found": len(result.commands),
        "commands_inactive": len(result.inactive_commands),
        "imports_found": len(imported_modules),
        "dangerous_calls_checked": len(calls),
        "error_handlers_found": has_error_handler,
        "environment_config_found": uses_env,
        "main_guard_found": has_main_guard,
    })
    result.score = max(1, min(100, result.score))
    return result


def score_label(score: int) -> tuple[str, str]:
    score = max(1, min(100, int(score)))
    if score <= 19:
        return "Критический", "#ef4444"
    if score <= 49:
        return "Почти критичный", "#f97316"
    if score <= 79:
        return "Нормально", "#3b82f6"
    return "Хороший", "#22c55e"


def _parse_requirements(raw: str) -> set[str]:
    names = set()
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "-")):
            continue
        match = re.match(r"([A-Za-z0-9_.-]+)", line)
        if match:
            names.add(match.group(1).lower().replace("_", "-"))
    return names


def _dependency_findings(imports: set[str], requirements: set[str], has_requirements: bool) -> list[dict]:
    module_to_package = {
        "discord": "discord.py", "dotenv": "python-dotenv", "PIL": "pillow",
        "yaml": "pyyaml", "cv2": "opencv-python", "bs4": "beautifulsoup4",
        "Crypto": "pycryptodome", "google": "google-api-python-client", "aiohttp": "aiohttp",
        "requests": "requests", "flask": "flask", "fastapi": "fastapi",
    }
    external = {m for m in imports if m not in sys.stdlib_module_names and m not in {"__future__"}}
    findings = []
    if external and not has_requirements:
        findings.append({
            "severity": "medium", "category": "Зависимости",
            "message": "В проекте есть сторонние импорты, но requirements.txt не найден.",
            "recommendation": "Добавь requirements.txt с библиотеками и версиями, необходимыми для запуска.",
        })
    elif has_requirements:
        declared = set(requirements)
        missing = []
        for module in external:
            package = module_to_package.get(module, module.lower().replace("_", "-"))
            if package not in declared:
                missing.append(f"{module} (пакет {package})")
        if missing:
            findings.append({
                "severity": "medium", "category": "Зависимости",
                "message": "В requirements.txt не объявлены возможные зависимости: " + ", ".join(sorted(missing)[:12]) + ("…" if len(missing) > 12 else ""),
                "recommendation": "Добавь отсутствующие сторонние пакеты в requirements.txt и проверь их версии.",
            })
    return findings


def analyze_source_path(path: str | Path) -> dict:
    path = Path(path)
    results: list[FileAnalysis] = []
    requirements: set[str] = set()
    has_requirements = False
    all_imports: set[str] = set()
    local_modules: set[str] = set()

    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path, "r") as archive:
            entries = [info for info in archive.infolist() if not info.is_dir()]
            total_size = sum(info.file_size for info in entries)
            if total_size > MAX_ARCHIVE_BYTES:
                raise ValueError("Архив слишком большой: лимит распакованного содержимого — 50 МБ.")
            py_infos = []
            for info in entries:
                posix = PurePosixPath(info.filename)
                if posix.is_absolute() or ".." in posix.parts or info.filename.startswith("__MACOSX/"):
                    continue
                if posix.name.lower() == "requirements.txt":
                    requirements.update(_parse_requirements(archive.read(info).decode("utf-8", errors="replace")))
                    has_requirements = True
                if posix.suffix.lower() == ".py":
                    py_infos.append(info)
            if len(py_infos) > MAX_PY_FILES:
                raise ValueError(f"В архиве слишком много Python-файлов (лимит — {MAX_PY_FILES}).")
            for info in py_infos:
                posix = PurePosixPath(info.filename)
                if posix.name != "__init__.py":
                    local_modules.add(posix.stem.lower().replace("-", "_"))
                else:
                    local_modules.add(posix.parent.name.lower().replace("-", "_"))
                source = archive.read(info).decode("utf-8", errors="replace")
                item = analyze_python_text(source, info.filename)
                results.append(item)
                all_imports.update(item_imports(source))
    elif path.suffix.lower() == ".py":
        source = path.read_text(encoding="utf-8", errors="replace")
        item = analyze_python_text(source, path.name)
        results.append(item)
        all_imports.update(item_imports(source))
    else:
        raise ValueError("Поддерживаются Python-файлы .py и архивы .zip с исходниками.")

    if not results:
        raise ValueError("В выбранном файле не найдено Python-исходников.")

    dependency_imports = {name for name in all_imports if name.lower().replace("-", "_") not in local_modules}
    dependency_findings = _dependency_findings(dependency_imports, requirements, has_requirements)
    total_commands = sum(len(x.commands) for x in results)
    inactive = sum(len(x.inactive_commands) for x in results)
    base_score = round(sum(x.score for x in results) / len(results))
    deductions = sum(7 if f["severity"] == "medium" else 3 for f in dependency_findings)
    avg_score = max(1, base_score - deductions)
    all_findings = [dict(f, file=r.path) for r in results for f in r.findings] + [dict(f, file="requirements.txt / проект") for f in dependency_findings]
    if any(f["severity"] == "critical" for f in all_findings):
        avg_score = min(avg_score, 19)
    issues = [f"{r.path}: {issue}" for r in results for issue in r.issues]
    issues.extend(f["message"] for f in dependency_findings)
    recommendations = list(dict.fromkeys([rec for r in results for rec in r.recommendations] + [f["recommendation"] for f in dependency_findings]))
    return {
        "files": results,
        "file_count": len(results),
        "command_count": total_commands,
        "inactive_count": inactive,
        "active_count": max(0, total_commands - inactive),
        "score": avg_score,
        "label": score_label(avg_score)[0],
        "issues": issues,
        "recommendations": recommendations,
        "findings": all_findings,
        "checked_imports": len(all_imports),
        "requirements_found": has_requirements,
        "requirements_count": len(requirements),
        "syntax_ok": all(x.syntax_ok for x in results),
        "static_analysis_only": True,
    }


def item_imports(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
    return found


def is_newer_version(latest: str, current: str) -> bool:
    def parts(v: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", v)
        return tuple(int(x) for x in nums[:4]) or (0,)
    a, b = parts(latest), parts(current)
    length = max(len(a), len(b))
    return a + (0,) * (length - len(a)) > b + (0,) * (length - len(b))


def login_required(is_authenticated: bool) -> bool:
    """Return True when the UI must block access until Discord OAuth succeeds."""
    return not bool(is_authenticated)
