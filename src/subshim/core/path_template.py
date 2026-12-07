from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import ClassVar

from subshim.core.models import TrackMetadata


@dataclass
class RenderResult:
    path: PurePosixPath
    warnings: list[str]


class PathTemplate:
    """Рендерит шаблон пути из метаданных трека.

    Поддерживаемые плейсхолдеры:
    - {artist}, {artistLetter}, {album}, {title}
    - {track}, {disc}, {year}, {genre}, {quality}
    - {date}, {date:FORMAT} — текущая дата (strftime)
    - Условные блоки {if:field}...{/if} — planned
    """

    # Регулярка для плейсхолдеров: {field} или {field:format}
    PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([^}]+))?\}")

    # Запрещённые символы в компонентах пути (Win + Unix + общие)
    INVALID_CHARS = r'[<>:"|?*\x00-\x1f]'
    # Зарезервированные имена Windows
    RESERVED_NAMES: ClassVar[frozenset[str]] = frozenset(
        {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            "COM1",
            "COM2",
            "COM3",
            "COM4",
            "COM5",
            "COM6",
            "COM7",
            "COM8",
            "COM9",
            "LPT1",
            "LPT2",
            "LPT3",
            "LPT4",
            "LPT5",
            "LPT6",
            "LPT7",
            "LPT8",
            "LPT9",
        }
    )

    def __init__(self, template: str) -> None:
        self.template = template
        self._validate_template()

    def _validate_template(self) -> None:
        """Базовая валидация шаблона."""
        if not self.template or not self.template.strip():
            raise ValueError("Template cannot be empty")

        # Проверяем, что все фигурные скобки сбалансированы
        open_braces = self.template.count("{")
        close_braces = self.template.count("}")
        if open_braces != close_braces:
            raise ValueError(f"Unbalanced braces in template: {self.template}")

    def render(self, metadata: TrackMetadata) -> PurePosixPath:
        """Рендерит шаблон в путь.

        Returns:
            PurePosixPath — относительный путь (без расширения).
            Расширение добавляется вызывающим кодом на основе code/container.
        """
        return self.render_with_warnings(metadata).path

    def render_with_warnings(self, metadata: TrackMetadata) -> RenderResult:
        """Рендерит с возвратом предупреждений."""
        warnings: list[str] = []

        # Подготовка значений
        values = self._prepare_values(metadata, warnings)

        def _convert_date_format(fmt: str) -> str:
            """Convert .NET/Python date format to strftime format."""
            # Use regex to replace tokens without affecting already-replaced parts
            import re

            token_pattern = re.compile(r"(yyyy|yy|MM|dd|HH|mm|ss|fff|M|d|H|m|s)")

            def replace_token(match: re.Match[str]) -> str:
                token = match.group(1)
                mapping: dict[str, str] = {
                    "yyyy": "%Y",
                    "yy": "%y",
                    "MM": "%m",
                    "dd": "%d",
                    "HH": "%H",
                    "mm": "%M",
                    "ss": "%S",
                    "fff": "%f",
                    "M": "%-m",
                    "d": "%-d",
                    "H": "%-H",
                    "m": "%-M",
                    "s": "%-S",
                }
                return mapping.get(token, token)

            return token_pattern.sub(replace_token, fmt)

        # Рендеринг
        def replace(match: re.Match[str]) -> str:
            key = match.group(1)
            fmt = match.group(2)
            val = values.get(key)
            if val is None or val == "":
                return ""  # Пустое значение — сегмент удалится позже
            if fmt:
                try:
                    if key == "date":
                        from datetime import datetime

                        strftime_fmt = _convert_date_format(fmt)
                        return datetime.now().strftime(strftime_fmt)
                    # Для остальных полей применяем Python format specifier
                    return format(val, fmt)
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"Format error for {{{key}:{fmt}}}: {e}")
                    return str(val)
            return str(val)

        rendered = self.PLACEHOLDER_RE.sub(replace, self.template)

        # Постобработка: санитизация каждого сегмента
        segments = rendered.split("/")
        clean_segments = []
        for seg in segments:
            clean = self._sanitize_segment(seg)
            if clean:  # Пропускаем пустые сегменты
                clean_segments.append(clean)

        # Очистка разделителей: двойные дефисы, лишние пробелы
        final_segments = []
        for seg in clean_segments:
            # Заменяем множественные дефисы/подчеркивания на один
            seg = re.sub(r"[-_]{2,}", "-", seg)
            # Не убираем _ в начале/конце — они могут быть от reserved names
            seg = seg.strip(" -.")
            if seg:
                final_segments.append(seg)

        path = PurePosixPath(*final_segments) if final_segments else PurePosixPath(".")
        return RenderResult(path=path, warnings=warnings)

    def _prepare_values(
        self, metadata: TrackMetadata, warnings: list[str]
    ) -> dict[str, str | int]:
        """Подготавливает словарь значений для подстановки."""
        values: dict[str, str | int] = {
            "artist": metadata.artist or "",
            "album": metadata.album or "",
            "title": metadata.title or "",
            "track": metadata.track_number if metadata.track_number else 0,
            "disc": metadata.disc_number if metadata.disc_number else 0,
            "year": metadata.year if metadata.year else 0,
            "genre": metadata.genre or "",
            "quality": metadata.extra.get("quality", "unknown"),
            "album_artist": metadata.album_artist or "",
        }

        # artistLetter — первая буква исполнителя (латиница/кириллица)
        if metadata.artist:
            first = metadata.artist.strip()[0].upper()
            # Транслитерация для кириллицы (базовая)
            cyr_to_lat = {
                "А": "A",
                "Б": "B",
                "В": "V",
                "Г": "G",
                "Д": "D",
                "Е": "E",
                "Ё": "E",
                "Ж": "Zh",
                "З": "Z",
                "И": "I",
                "Й": "Y",
                "К": "K",
                "Л": "L",
                "М": "M",
                "Н": "N",
                "О": "O",
                "П": "P",
                "Р": "R",
                "С": "S",
                "Т": "T",
                "У": "U",
                "Ф": "F",
                "Х": "Kh",
                "Ц": "Ts",
                "Ч": "Ch",
                "Ш": "Sh",
                "Щ": "Shch",
                "Ъ": "",
                "Ы": "Y",
                "Ь": "",
                "Э": "E",
                "Ю": "Yu",
                "Я": "Ya",
            }
            values["artistLetter"] = cyr_to_lat.get(first, first)
        else:
            values["artistLetter"] = "#"

        # date — текущая дата (фориматируется в replace)
        values["date"] = "now"

        return values

    def _sanitize_segment(self, segment: str) -> str:
        """Санитизирует один сегмент пути."""
        # Удаляем недопустимые символы
        segment = re.sub(self.INVALID_CHARS, "", segment)

        # Удаляем завершающие точки и пробелы (проблема для Windows)
        segment = segment.rstrip(". ")

        # Проверка на зарезервированные имена Windows
        if segment.upper() in self.RESERVED_NAMES:
            segment = f"_{segment}_"

        # Ограничение длины (255 байт в UTF-8 — безопасный лимит для mayoría ФС)
        # Обрезаем по символам, но проверяем байты
        while segment and len(segment.encode("utf-8")) > 255:
            segment = segment[:-1]

        return segment.strip()


def render_path(template: str, metadata: TrackMetadata) -> PurePosixPath:
    """Удобная функция для одноразового рендера."""
    return PathTemplate(template).render(metadata)
