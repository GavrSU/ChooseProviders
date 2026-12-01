"""Чтение и запись конфига OpenCode (`opencode.jsonc` / `opencode.json`).

Задача: менять только секцию `providers`, не трогая остальной файл — комментарии,
порядок ключей и чужие настройки остаются как были. JSONC разбирается вручную:
комментарии `//` и `/* */`, висячие запятые, BOM.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

SCHEMA_URL = "https://opencode.ai/config.json"
PROVIDERS_KEY = "providers"


# --------------------------------------------------------------- поиск файла


def config_candidates(home: Path | None = None) -> list[Path]:
    """Где OpenCode держит глобальный конфиг, в порядке приоритета."""
    home = home or Path.home()
    base = home / ".config" / "opencode"
    return [base / "opencode.jsonc", base / "opencode.json"]


def find_config(override: str = "", home: Path | None = None) -> Path:
    """Путь к конфигу. Если ничего нет — путь по умолчанию (файл будет создан)."""
    if override:
        return Path(override).expanduser()
    env = os.environ.get("OPENCODE_CONFIG", "").strip()
    if env:
        return Path(env).expanduser()
    candidates = config_candidates(home)
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


def is_routerai_provider(provider: dict) -> bool:
    """Провайдер настроен на routerai.ru (только такие модели есть в ценах)."""
    if not isinstance(provider, dict):
        return False
    base_url = str(provider_settings(provider).get("baseURL") or "").strip()
    host = urlparse(base_url).netloc.lower()
    return host == "routerai.ru" or host.endswith(".routerai.ru")


def routerai_model_entries(providers: dict) -> list[tuple[str, str, str, str]]:
    """Модели routerai из `providers`: (url, model_key, model_id, name).

    Единственный источник списка моделей для всего приложения. Ключ совпадает
    с тем, который даёт парсер routerai, поэтому снимки цен находятся сразу.
    """
    entries: list[tuple[str, str, str, str]] = []
    for provider_id, provider in providers.items():
        if provider_id != "routerai" and not is_routerai_provider(provider):
            continue
        for model_id, model in provider_models(provider).items():
            name = ""
            if isinstance(model, dict):
                name = str(model.get("name") or "").strip()
            entries.append(
                (
                    f"https://routerai.ru/models/{model_id}",
                    f"routerai:{model_id}",
                    model_id,
                    name,
                )
            )
    return entries


def real_config_path(override: str = "", home: Path | None = None) -> Path:
    """Настоящий глобальный конфиг OpenCode для вкладки «Реальный конфиг».

    Сначала `$OPENCODE_CONFIG`, затем стандартный `~/.config/opencode`, и только
    если его нет — путь из настроек приложения. Так старые/временные пути не
    подменяют реальный конфиг.
    """
    env = os.environ.get("OPENCODE_CONFIG", "").strip()
    if env:
        env_path = Path(env).expanduser()
        if env_path.exists():
            return env_path
    candidates = config_candidates(home)
    for path in candidates:
        if path.exists():
            return path
    if override:
        return Path(override).expanduser()
    return candidates[0]


# ------------------------------------------------------------------ jsonc


def _skip_ws(text: str, index: int) -> int:
    """Пропустить пробелы и комментарии."""
    length = len(text)
    while index < length:
        char = text[index]
        if char in " \t\r\n\ufeff":
            index += 1
        elif char == "/" and text.startswith("//", index):
            index += 2
            while index < length and text[index] not in "\r\n":
                index += 1
        elif char == "/" and text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = length if end < 0 else end + 2
        else:
            break
    return index


def strip_comments(text: str) -> str:
    """Убрать комментарии и висячие запятые, не задевая строки."""
    out: list[str] = []
    index, length = 0, len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < length:
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if char == "/" and text.startswith("//", index):
            while index < length and text[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = length if end < 0 else end + 2
            continue
        if char == ",":
            following = _skip_ws(text, index + 1)
            if following < length and text[following] in "}]":
                index += 1
                continue
        out.append(char)
        index += 1
    return "".join(out)


def parse_jsonc(text: str) -> dict:
    cleaned = strip_comments(text.lstrip("\ufeff"))
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("корень конфига должен быть объектом JSON")
    return data


# ------------------------------------------------- разбор позиций в документе


def _scan_string(text: str, index: int) -> int:
    """text[index] == '"'. Вернуть индекс сразу после закрывающей кавычки."""
    index += 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == '"':
            return index + 1
        index += 1
    raise ValueError("незакрытая строка в JSONC")


def _scan_value(text: str, index: int) -> int:
    """Вернуть индекс сразу после значения, начиная с index."""
    length = len(text)
    if index >= length:
        raise ValueError("неожиданный конец файла")
    char = text[index]
    if char == '"':
        return _scan_string(text, index)
    if char in "{[":
        depth = 0
        while index < length:
            char = text[index]
            if char == '"':
                index = _scan_string(text, index)
                continue
            if char == "/" and text.startswith("//", index):
                while index < length and text[index] not in "\r\n":
                    index += 1
                continue
            if char == "/" and text.startswith("/*", index):
                end = text.find("*/", index + 2)
                index = length if end < 0 else end + 2
                continue
            if char in "{[":
                depth += 1
            elif char in "}]":
                depth -= 1
                if depth == 0:
                    return index + 1
            index += 1
        raise ValueError("незакрытый объект в JSONC")
    while index < length and text[index] not in " \t\r\n,}]":
        index += 1
    return index


@dataclass
class Member:
    key: str
    key_start: int
    value_start: int
    value_end: int


def _object_members(text: str, open_index: int) -> list[Member]:
    """Члены объекта, который начинается с `text[open_index] == '{'`."""
    index = open_index
    if index >= len(text) or text[index] != "{":
        raise ValueError("ожидался объект {...}")
    members: list[Member] = []
    index += 1
    length = len(text)
    while True:
        index = _skip_ws(text, index)
        if index >= length:
            raise ValueError("незакрытый объект конфига")
        if text[index] == "}":
            return members
        if text[index] == ",":
            index += 1
            continue
        if text[index] != '"':
            raise ValueError(f"ожидался ключ в позиции {index}")
        key_start = index
        key_end = _scan_string(text, index)
        key = json.loads(text[key_start:key_end])
        index = _skip_ws(text, key_end)
        if index >= length or text[index] != ":":
            raise ValueError(f"ожидалось ':' после ключа {key!r}")
        value_start = _skip_ws(text, index + 1)
        value_end = _scan_value(text, value_start)
        members.append(Member(key, key_start, value_start, value_end))
        index = value_end


def _top_level_members(text: str) -> tuple[list[Member], int, int]:
    """(ключи верхнего уровня, индекс '{', индекс '}')."""
    start = _skip_ws(text, 0)
    if start >= len(text) or text[start] != "{":
        raise ValueError("конфиг должен начинаться с объекта {...}")
    members: list[Member] = []
    index = start + 1
    length = len(text)
    while True:
        index = _skip_ws(text, index)
        if index >= length:
            raise ValueError("незакрытый объект конфига")
        if text[index] == "}":
            return members, start, index
        if text[index] == ",":
            index += 1
            continue
        if text[index] != '"':
            raise ValueError(f"ожидался ключ в позиции {index}")
        key_start = index
        key_end = _scan_string(text, index)
        key = json.loads(text[key_start:key_end])
        index = _skip_ws(text, key_end)
        if index >= length or text[index] != ":":
            raise ValueError(f"ожидалось ':' после ключа {key!r}")
        value_start = _skip_ws(text, index + 1)
        value_end = _scan_value(text, value_start)
        members.append(Member(key, key_start, value_start, value_end))
        index = value_end


def find_member(text: str, path: list[str] | tuple[str, ...]) -> Member | None:
    """Найти вложенный ключ по пути, например `providers → routerai → models`."""
    if not path:
        return None
    index = _skip_ws(text, 0)
    member: Member | None = None
    for depth, key in enumerate(path):
        if index >= len(text) or text[index] != "{":
            return None
        members = _object_members(text, index)
        member = next((item for item in members if item.key == key), None)
        if member is None:
            return None
        if depth < len(path) - 1:
            index = _skip_ws(text, member.value_start)
    return member


def path_line_range(
    text: str, path: list[str] | tuple[str, ...]
) -> tuple[int, int] | None:
    """Границы строки с ключом `path` в тексте конфига.

    Возвращает позиции начала и конца строки (без завершающего перевода строки).
    """
    member = find_member(text, path)
    if member is None:
        return None
    line_start = text.rfind("\n", 0, member.key_start) + 1
    line_end = text.find("\n", member.value_end)
    if line_end < 0:
        line_end = len(text)
    return line_start, line_end


# ------------------------------------------------------------- форматирование


def _indent_unit(text: str) -> str:
    match = re.search(r"\n([ \t]+)\S", text)
    return match.group(1) if match else "  "


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _dump(value: object, unit: str, prefix: str, newline: str, level: int = 0) -> str:
    """Как json.dumps, но короткие списки скаляров остаются в одну строку."""
    if isinstance(value, dict):
        if not value:
            return "{}"
        inner = prefix + unit * (level + 1)
        items = [
            f"{json.dumps(str(key), ensure_ascii=False)}: "
            f"{_dump(item, unit, prefix, newline, level + 1)}"
            for key, item in value.items()
        ]
        return "{" + newline + inner + ("," + newline + inner).join(items) + newline + prefix + unit * level + "}"
    if isinstance(value, list):
        if not value:
            return "[]"
        if all(not isinstance(item, (dict, list)) for item in value):
            inline = "[" + ", ".join(json.dumps(item, ensure_ascii=False) for item in value) + "]"
            if len(inline) <= 70:
                return inline
        inner = prefix + unit * (level + 1)
        items = [_dump(item, unit, prefix, newline, level + 1) for item in value]
        return "[" + newline + inner + ("," + newline + inner).join(items) + newline + prefix + unit * level + "]"
    return json.dumps(value, ensure_ascii=False)


def _render(value: object, unit: str, prefix: str, newline: str) -> str:
    return _dump(value, unit, prefix, newline)


def _line_indent(text: str, position: int) -> str:
    line_start = text.rfind("\n", 0, position) + 1
    chunk = text[line_start:position]
    return chunk if chunk.strip() == "" else ""


def replace_member(text: str, key: str, value: object) -> str:
    """Заменить (или добавить) ключ верхнего уровня, сохранив остальной текст."""
    members, open_index, close_index = _top_level_members(text)
    unit = _indent_unit(text)
    newline = _newline(text)

    for member in members:
        if member.key != key:
            continue
        prefix = _line_indent(text, member.key_start)
        rendered = _render(value, unit, prefix, newline)
        return text[: member.value_start] + rendered + text[member.value_end :]

    outer_indent = _line_indent(text, open_index)
    rendered = _render(value, unit, unit, newline)

    if not members:
        block = f"{newline}{unit}{json.dumps(key, ensure_ascii=False)}: {rendered}"
        return text[: open_index + 1] + block + newline + outer_indent + text[close_index:]

    last = members[-1]
    after = _skip_ws(text, last.value_end)
    has_comma = after < len(text) and text[after] == ","
    insert_at = after + 1 if has_comma else last.value_end
    lead = "" if has_comma else ","
    block = f"{lead}{newline}{unit}{json.dumps(key, ensure_ascii=False)}: {rendered}"

    gap = text[insert_at:close_index]
    if gap.strip() == "":
        # между последним значением и '}' только пробелы — приводим отступ в порядок
        return text[:insert_at] + block + newline + outer_indent + text[close_index:]
    # есть комментарии — вставляем перед закрывающей скобкой, ничего не удаляя
    return text[:close_index] + block + f"{newline}{outer_indent}" + text[close_index:]


def new_document(providers: dict) -> str:
    document = {"$schema": SCHEMA_URL, PROVIDERS_KEY: providers}
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def render_providers_text(document: "Document", providers: dict) -> str:
    """Текст конфига с подменённой секцией providers — без записи на диск."""
    if not document.exists or not document.text.strip():
        return new_document(providers)
    if document.error:
        raise ValueError(document.error)
    return replace_member(document.text, PROVIDERS_KEY, providers)


# ------------------------------------------------------------------ документ


@dataclass
class Document:
    path: Path
    exists: bool
    text: str = ""
    data: dict = field(default_factory=dict)
    error: str | None = None
    mtime: float | None = None
    bom: bool = False

    @classmethod
    def load(cls, path: Path) -> Document:
        path = Path(path)
        if not path.exists():
            return cls(path=path, exists=False)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return cls(path=path, exists=True, error=f"не удалось прочитать файл: {exc}")
        bom = raw.startswith(b"\xef\xbb\xbf")
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return cls(path=path, exists=True, bom=bom, error="файл не в кодировке UTF-8")
        if not text.strip():
            # пустой файл считаем отсутствующим: при сохранении создадим заново
            return cls(path=path, exists=False, bom=bom)
        try:
            data = parse_jsonc(text)
        except (ValueError, json.JSONDecodeError) as exc:
            return cls(path=path, exists=True, text=text, bom=bom, error=f"ошибка в JSONC: {exc}")
        mtime = path.stat().st_mtime
        return cls(path=path, exists=True, text=text, data=data, mtime=mtime, bom=bom)

    @property
    def is_jsonc(self) -> bool:
        return self.path.suffix.lower() == ".jsonc"

    @property
    def providers(self) -> dict:
        value = self.data.get(PROVIDERS_KEY) if isinstance(self.data, dict) else None
        return value if isinstance(value, dict) else {}

    def changed_on_disk(self) -> bool:
        if not self.exists or self.mtime is None or not self.path.exists():
            return False
        return abs(self.path.stat().st_mtime - self.mtime) > 0.001

    def save(self, providers: dict) -> Document:
        """Записать секцию providers и вернуть перечитанный документ."""
        if self.error:
            raise ValueError(f"файл не разобран, запись отменена: {self.error}")

        if not self.exists:
            text = new_document(providers)
        else:
            text = replace_member(self.text, PROVIDERS_KEY, providers)

        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.exists:
            backup = self.path.with_name(self.path.name + ".bak")
            try:
                shutil.copyfile(self.path, backup)
            except OSError:
                pass

        payload = text.encode("utf-8")
        if self.bom:
            payload = b"\xef\xbb\xbf" + payload
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, self.path)

        return Document.load(self.path)

    def save_text(self, text: str) -> "Document":
        """Записать файл как есть после ручной правки JSON/JSONC.

        Текст проверяется парсером, чтобы не сохранить синтаксически битый файл.
        Остальные настройки, комментарии и форматирование сохраняются полностью.
        """
        parse_jsonc(text)
        if self.exists:
            backup = self.path.with_name(self.path.name + ".bak")
            try:
                shutil.copyfile(self.path, backup)
            except OSError:
                pass
        payload = text.encode("utf-8")
        if self.bom:
            payload = b"\xef\xbb\xbf" + payload
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, self.path)
        return Document.load(self.path)


# ------------------------------------------------------------ поля провайдера


def provider_settings(provider: dict) -> dict:
    settings = provider.get("settings")
    return settings if isinstance(settings, dict) else {}


def provider_models(provider: dict) -> dict:
    models = provider.get("models")
    return models if isinstance(models, dict) else {}


def model_pin(model: dict) -> list[str]:
    """`body.provider.only` — список провайдеров-апстримов, если модель привязана."""
    body = model.get("body")
    if not isinstance(body, dict):
        return []
    provider = body.get("provider")
    if not isinstance(provider, dict):
        return []
    only = provider.get("only")
    if isinstance(only, str):
        return [only]
    if isinstance(only, list):
        return [str(item) for item in only]
    return []


def model_cost(model: dict) -> dict:
    cost = model.get("cost")
    return cost if isinstance(cost, dict) else {}


def cost_value(model: dict, name: str) -> float | None:
    raw = model_cost(model).get(name)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def set_cost(
    model: dict,
    input_rub: float,
    output_rub: float,
    cache_rub: float | None,
    cache_write_rub: float | None = None,
) -> None:
    """Прописать цену за 1M токенов, не задевая прочие поля cost."""
    set_cost_field(model, "input", input_rub)
    set_cost_field(model, "output", output_rub)
    set_cost_field(model, "cache_read", cache_rub)
    if cache_write_rub is not None:
        set_cost_field(model, "cache_write", cache_write_rub)


def set_cost_field(model: dict, name: str, value: float | None) -> None:
    cost = dict(model_cost(model))
    if value and value > 0:
        cost[name] = round(float(value), 2)
    else:
        cost.pop(name, None)
    if cost:
        model["cost"] = cost
    else:
        model.pop("cost", None)


def clear_cost(model: dict) -> None:
    model.pop("cost", None)


def clear_limit(model: dict) -> None:
    model.pop("limit", None)


def set_limit(model: dict, context: int | None, output: int | None) -> None:
    limit = model.get("limit")
    limit = dict(limit) if isinstance(limit, dict) else {}
    if context:
        limit["context"] = int(context)
    else:
        limit.pop("context", None)
    if output:
        limit["output"] = int(output)
    else:
        limit.pop("output", None)
    if limit:
        model["limit"] = limit
    else:
        model.pop("limit", None)


def limit_value(model: dict, name: str) -> int | None:
    limit = model.get("limit")
    if not isinstance(limit, dict):
        return None
    raw = limit.get(name)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return int(raw)


def new_provider(provider_id: str) -> dict:
    return {
        "name": provider_id,
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {},
        "models": {},
    }


def clean_provider(provider: dict) -> dict:
    """Убрать пустые словари, чтобы файл не засорялся."""
    result = dict(provider)
    if isinstance(result.get("settings"), dict) and not result["settings"]:
        result.pop("settings", None)
    if isinstance(result.get("models"), dict) and not result["models"]:
        result.pop("models", None)
    return result


def model_limit_map(path: Path) -> dict[str, tuple[int | None, int | None]]:
    """`provider:model` -> (контекст, выход) из limit моделей конфига."""
    document = Document.load(Path(path))
    result: dict[str, tuple[int | None, int | None]] = {}
    for provider_id, provider in document.providers.items():
        if not isinstance(provider, dict):
            continue
        for model_id, model in provider_models(provider).items():
            if not isinstance(model, dict):
                continue
            context = limit_value(model, "context")
            output = limit_value(model, "output")
            if context or output:
                result[f"{provider_id}:{model_id}"] = (context, output)
    return result


def limits_for(
    limits_map: dict[str, tuple[int | None, int | None]],
    model_key: str,
) -> tuple[int | None, int | None] | None:
    """Найти limit по полному ключу, иначе по одному ID модели (если он однозначен)."""
    exact = limits_map.get(model_key)
    if exact is not None:
        return exact
    model_id = model_key.split(":", 1)[-1]
    matches = [
        value
        for key, value in limits_map.items()
        if key.split(":", 1)[-1] == model_id
    ]
    return matches[0] if len(matches) == 1 else None


def find_model_entry(providers: dict, model_key: str) -> tuple[str, dict] | None:
    """(provider_id, model) по `provider:model`, иначе по одному model_id.

    Как и `limits_for`, не угадывает при неоднозначности: если одна и та же
    модель есть у двух провайдеров, а полный ключ не совпал — вернём None.
    """
    model_id = model_key.split(":", 1)[-1]
    loose: list[tuple[str, dict]] = []
    for provider_id, provider in providers.items():
        if not isinstance(provider, dict):
            continue
        for key, model in provider_models(provider).items():
            if not isinstance(model, dict):
                continue
            if f"{provider_id}:{key}" == model_key:
                return provider_id, model
            if key == model_id:
                loose.append((provider_id, model))
    return loose[0] if len(loose) == 1 else None


def apply_limits(
    path: Path,
    model_key: str,
    context: int | None,
    output: int | None,
) -> Path:
    """Прописать `limit.context` и `limit.output` модели, сохранив остальной файл."""
    return _edit_model(path, model_key, lambda model: set_limit(model, context, output))


def slug(text: str) -> str:
    """«Pearl Research» -> «pearl-research»: так routerai называет провайдера."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def set_pin(model: dict, providers: list[str] | None) -> None:
    """`body.provider.only` — какие апстримы разрешены для модели."""
    body = model.get("body")
    body = dict(body) if isinstance(body, dict) else {}
    provider = body.get("provider")
    provider = dict(provider) if isinstance(provider, dict) else {}
    if providers:
        provider["only"] = list(providers)
    else:
        provider.pop("only", None)
    if provider:
        body["provider"] = provider
    else:
        body.pop("provider", None)
    if body:
        model["body"] = body
    else:
        model.pop("body", None)


def apply_pin(
    path: Path, model_key: str, provider: str, tag: str | None = None
) -> Path:
    """Привязать модель к провайдеру (`body.provider.only`)."""
    pin = tag.strip() if tag and tag.strip() else slug(provider)
    return _edit_model(path, model_key, lambda model: set_pin(model, [pin]))


def _edit_model(path: Path, model_key: str, mutate) -> Path:
    document = Document.load(Path(path))
    if not document.exists:
        raise ValueError(f"конфиг OpenCode не найден: {document.path}")
    if document.error:
        raise ValueError(document.error)

    providers = copy.deepcopy(document.providers)
    found = find_model_entry(providers, model_key)
    if found is None:
        raise ValueError(
            f"модель {model_key} не найдена в конфиге OpenCode — добавьте её через «OpenCode»"
        )
    _, model = found
    mutate(model)
    document.save({key: clean_provider(value) for key, value in providers.items()})
    return document.path
