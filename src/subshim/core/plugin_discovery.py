"""Обнаружение провайдеров через entry_points с проверкой версии API плагинов.

Читает ``Provides-Extra`` из метаданных пакета провайдера **до импорта его кода**,
сверяет объявленную версию плагина с ``PLUGIN_API_VERSION`` и пропускает
несовместимые провайдеры с предупреждением, не падая.

Built-in провайдеры (поставляются вместе с core) не сравниваются по версии —
они совместимы по определению.
"""

from __future__ import annotations

import importlib.metadata
import logging

from subshim.core.provider import PLUGIN_API_VERSION

logger = logging.getLogger(__name__)

_CORE_DIST_NAME = "subshim"
_PLUGIN_API_PREFIX = "subshim-plugin-api-"


def is_builtin(entry_point: importlib.metadata.EntryPoint) -> bool:
    """True, если провайдер встроен в core-пакет (не требует проверки версии)."""
    dist = entry_point.dist
    if dist is None:
        return False
    return dist.metadata.get("Name", "") == _CORE_DIST_NAME


def declared_plugin_api(
    entry_point: importlib.metadata.EntryPoint,
) -> str | None:
    """Читает заявленную версию плагина из ``Provides-Extra`` пакета, не импортируя код.

    Возвращает версию, если объявлен ровно один extra с префиксом
    ``subshim-plugin-api-``. Возвращает ``None`` при нуле или более чем одном
    таком extra — в обоих случаях провайдер пропускается.
    """
    dist = entry_point.dist
    if dist is None:
        return None
    versions: list[str] = []
    for extra in dist.metadata.get_all("Provides-Extra") or []:
        if extra.startswith(_PLUGIN_API_PREFIX):
            versions.append(extra[len(_PLUGIN_API_PREFIX) :])
    if len(versions) == 1:
        return versions[0]
    return None


def classify_entry_point(
    entry_point: importlib.metadata.EntryPoint,
) -> tuple[bool, str | None, str | None]:
    """Классифицировать entry point провайдера.

    Возвращает ``(is_builtin, declared_plugin_api, skip_reason)``.
    ``skip_reason`` равен ``None``, когда провайдер проходит проверку;
    иначе — одна из ``no_plugin_api_extra``, ``multiple_plugin_api_extra``,
    ``version_mismatch``.
    """
    if is_builtin(entry_point):
        return True, None, None
    declared = declared_plugin_api(entry_point)
    if declared is None:
        dist = entry_point.dist
        extras = (
            dist.metadata.get_all("Provides-Extra") or [] if dist is not None else []
        )
        version_extras = [e for e in extras if e.startswith(_PLUGIN_API_PREFIX)]
        reason: str
        if len(version_extras) == 0:
            reason = "no_plugin_api_extra"
        else:
            reason = "multiple_plugin_api_extra"
        return False, None, reason
    if declared != PLUGIN_API_VERSION:
        return False, declared, "version_mismatch"
    return False, declared, None


def discover_entry_points() -> list[importlib.metadata.EntryPoint]:
    """Возвращает entry points провайдеров, прошедшие проверку совместимости.

    Built-in провайдеры проходят без проверки версии. Community-провайдеры
    должны объявить ровно один extra ``subshim-plugin-api-<PLUGIN_API_VERSION>``.
    При несовпадении или отсутствии extra провайдер пропускается с warning.
    """
    discovered: list[importlib.metadata.EntryPoint] = []
    for entry_point in importlib.metadata.entry_points(group="subshim.providers"):
        _builtin, declared, reason = classify_entry_point(entry_point)
        if reason is not None:
            logger.warning(
                "plugin_api_skipped provider=%s reason=%s declared=%s expected=%s",
                entry_point.name,
                reason,
                declared,
                PLUGIN_API_VERSION,
            )
            continue
        discovered.append(entry_point)
    return discovered
