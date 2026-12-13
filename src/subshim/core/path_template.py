from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, ClassVar

from subshim.core.models import TrackMetadata


@dataclass
class RenderResult:
    path: PurePosixPath
    warnings: list[str]


class PathTemplate:
    """Рендерит шаблон пути из метаданных трека.

    Поддерживаемые плейсхолдеры:
    - {artist}, {artistLetter}, {album}, {title}
    - {track}, {disc}, {total_tracks}, {total_discs}, {year}, {genre}, {quality}
    - {album_artist}, {composer}, {lyricist}, {isrc}, {explicit}, {bpm}, {mood}
    - {date}, {date:FORMAT} — текущая дата (strftime)
    - Условные блоки {if:field}...{/if} с опциональной веткой {else}
    """

    # Регулярка для плейсхолдеров: {field} или {field:format}
    PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([^}]+))?\}")

    # Условные блоки
    IF_OPEN_RE = re.compile(r"\{if:([a-zA-Z_][a-zA-Z0-9_]*)\}")
    IF_CLOSE_RE = re.compile(r"\{/if\}")
    ELSE_RE = re.compile(r"\{else\}")
    # Любой маркер conditional-блока (для поиска границы текста)
    CONDITIONAL_MARKER_RE = re.compile(
        r"\{if:[a-zA-Z_][a-zA-Z0-9_]*\}|\{/if\}|\{else\}"
    )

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
        self._nodes = self._parse(self.template)

    def _validate_template(self) -> None:
        """Базовая валидация шаблона."""
        if not self.template or not self.template.strip():
            raise ValueError("Template cannot be empty")

        # Проверяем, что все фигурные скобки сбалансированы
        open_braces = self.template.count("{")
        close_braces = self.template.count("}")
        if open_braces != close_braces:
            raise ValueError(f"Unbalanced braces in template: {self.template}")

    def _parse(self, template: str) -> list[Any]:
        """Parse the template into nodes.

        A node is ("text", str) or ("if", field, if_nodes, else_nodes).

        Raises:
            ValueError: на некорректные условные блоки.
        """
        nodes: list[Any] = []
        i = 0
        n = len(template)
        text_buf: list[str] = []

        def flush_text() -> None:
            if text_buf:
                nodes.append(("text", "".join(text_buf)))
                text_buf.clear()

        while i < n:
            m_open = self.IF_OPEN_RE.match(template, i)
            if m_open:
                flush_text()
                field = m_open.group(1)
                if_body, else_body, i = self._parse_block_body(
                    template, m_open.end(), field
                )
                nodes.append(("if", field, if_body, else_body))
                continue

            m_close = self.IF_CLOSE_RE.match(template, i)
            if m_close:
                raise ValueError(
                    f"Unexpected {{/if}} without matching {{if:...}} at position {i}"
                )

            m_else = self.ELSE_RE.match(template, i)
            if m_else:
                raise ValueError(
                    f"Unexpected {{else}} without matching {{if:...}} at position {i}"
                )

            # Литерал до ближайшего conditional-маркера
            m_marker = self.CONDITIONAL_MARKER_RE.search(template, i)
            end = m_marker.start() if m_marker else n
            text_buf.append(template[i:end])
            i = end

        flush_text()
        return nodes

    def _parse_block_body(
        self, template: str, start: int, field: str
    ) -> tuple[list[Any], list[Any], int]:
        """Разбирает тело {if:field} ... {/if} с опциональной {else}.

        Возвращает (if_nodes, else_nodes, index_после_{/if}).
        """
        if_nodes: list[Any] = []
        else_nodes: list[Any] = []
        current = if_nodes
        i = start
        n = len(template)
        text_buf: list[str] = []
        saw_else = False

        def flush_text() -> None:
            nonlocal text_buf
            if text_buf:
                current.append(("text", "".join(text_buf)))
                text_buf = []

        while i < n:
            m_open = self.IF_OPEN_RE.match(template, i)
            if m_open:
                flush_text()
                # Вложенный блок полностью consumed рекурсивно (включая свой {/if})
                inner_if, inner_else, i = self._parse_block_body(
                    template, m_open.end(), m_open.group(1)
                )
                current.append(("if", m_open.group(1), inner_if, inner_else))
                continue

            m_close = self.IF_CLOSE_RE.match(template, i)
            if m_close:
                flush_text()
                return if_nodes, else_nodes, m_close.end()

            m_else = self.ELSE_RE.match(template, i)
            if m_else:
                if saw_else:
                    raise ValueError(
                        f"Multiple {{else}} branches in {{if:{field}}} block"
                    )
                saw_else = True
                flush_text()
                current = else_nodes
                i = m_else.end()
                continue

            m_marker = self.CONDITIONAL_MARKER_RE.search(template, i)
            end = m_marker.start() if m_marker else n
            text_buf.append(template[i:end])
            i = end

        raise ValueError(f"Unclosed {{if:{field}}} block — missing {{/if}}")

    def _convert_date_format(self, fmt: str) -> str:
        """Convert .NET/Python date format to strftime format."""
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

    def _render_text(
        self, text: str, values: dict[str, str | int], warnings: list[str]
    ) -> str:
        """Подставляет плейсхолдеры в фрагмент текста."""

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

                        strftime_fmt = self._convert_date_format(fmt)
                        return datetime.now().strftime(strftime_fmt)
                    return format(val, fmt)
                except Exception as e:  # noqa: BLE001 - a bad placeholder must not abort formatting
                    warnings.append(f"Format error for {{{key}:{fmt}}}: {e}")
                    return str(val)
            return str(val)

        return self.PLACEHOLDER_RE.sub(replace, text)

    def _render_nodes(
        self, nodes: list[Any], values: dict[str, str | int], warnings: list[str]
    ) -> str:
        """Рендерит список узлов в строку."""
        parts: list[str] = []
        for node in nodes:
            if node[0] == "text":
                parts.append(self._render_text(node[1], values, warnings))
            elif node[0] == "if":
                _, field, if_body, else_body = node
                val = values.get(field)
                present = val is not None and val != ""
                if present:
                    parts.append(self._render_nodes(if_body, values, warnings))
                else:
                    parts.append(self._render_nodes(else_body, values, warnings))
        return "".join(parts)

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

        # Рендеринг узлов (с условными блоками и плейсхолдерами)
        rendered = self._render_nodes(self._nodes, values, warnings)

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
            "total_tracks": metadata.total_tracks if metadata.total_tracks else 0,
            "total_discs": metadata.total_discs if metadata.total_discs else 0,
            "year": metadata.year if metadata.year else 0,
            "genre": metadata.genre or "",
            "quality": metadata.extra.get("quality", "unknown"),
            "album_artist": metadata.album_artist or "",
            "composer": metadata.composer or "",
            "lyricist": metadata.lyricist or "",
            "isrc": metadata.isrc or "",
            "explicit": "1" if metadata.explicit else "",
            "bpm": metadata.bpm if metadata.bpm else 0,
            "mood": metadata.mood or "",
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

        # Ограничение длины (255 байт в UTF-8 — безопасный лимит для большинства ФС)
        while segment and len(segment.encode("utf-8")) > 255:
            segment = segment[:-1]

        return segment.strip()


def render_path(template: str, metadata: TrackMetadata) -> PurePosixPath:
    """Удобная функция для одноразового рендера."""
    return PathTemplate(template).render(metadata)
