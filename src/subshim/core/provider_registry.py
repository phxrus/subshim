"""Реестр кандидатов провайдеров с изоляцией загрузки (эпик 2.1.2).

Отслеживает каждого кандидата с полями: имя, id, источник,
объявленная версия plugin-api, статус, причина, текст ошибки.
Падение при импорте или инициализации не роняет старт —
кандидату присваивается статус ``failed`` с текстом ошибки.
"""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass
from enum import Enum
from typing import Any

import structlog

from subshim.core.plugin_discovery import classify_entry_point
from subshim.core.provider import (
    PLUGIN_API_VERSION,
    ProviderRegistry as CoreProviderRegistry,
)

logger = structlog.get_logger()


class ProviderCandidateStatus(str, Enum):
    PENDING = "pending"
    LOADED = "loaded"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass
class ProviderCandidate:
    """Кандидат на регистрацию в реестре провайдеров.

    name      — имя entry point провайдера;
    id        — provider.id после успешной инстанциации (None до загрузки);
    source    — источник: ``<имя дистрибутива>#<имя entry point>``;
    declared_plugin_api — объявленная версия из Provides-Extra (None для built-in);
    status    — pending / loaded / failed / skipped;
    reason    — причина пропуска/ошибки (None при successo);
    error     — текст исключения при статусе failed (None иначе).
    """

    name: str
    id: str | None = None
    source: str | None = None
    declared_plugin_api: str | None = None
    status: ProviderCandidateStatus = ProviderCandidateStatus.PENDING
    reason: str | None = None
    error: str | None = None


class ProviderCandidateRegistry:
    """Реестр кандидатов провайдеров с изоляцией загрузки."""

    def __init__(self) -> None:
        self._candidates: dict[str, ProviderCandidate] = {}

    def candidates(self) -> list[ProviderCandidate]:
        """Все кандидаты в порядке регистрации."""
        return list(self._candidates.values())

    def get(self, name: str) -> ProviderCandidate | None:
        """Кандидат по имени entry point."""
        return self._candidates.get(name)

    def register_candidate(self, candidate: ProviderCandidate) -> None:
        """Зарегистрировать кандидата (перезаписывает по имени)."""
        self._candidates[candidate.name] = candidate

    async def load_discovered(
        self,
        core_registry: CoreProviderRegistry,
        settings: Any,
    ) -> None:
        """Загрузить всех обнаруженных кандидатов с изоляцией ошибок.

        Для каждого entry point группы ``subshim.providers`` создаётся
        ProviderCandidate с полями имя, id, источник, объявленная версия
        plugin-api, статус, причина. Built-in и прошедшие проверку версии
        кандидаты инстанцируются; исключение при импорте или инициализации
        не роняет старт — кандидату выставляется статус ``failed`` с текстом
        ошибки.
        """
        from subshim.api.main import canonical_provider_type

        for entry_point in importlib.metadata.entry_points(group="subshim.providers"):
            is_builtin_flag, declared, reason = classify_entry_point(entry_point)
            dist = entry_point.dist
            dist_name = dist.metadata.get("Name") if dist is not None else None
            source = f"{dist_name or 'unknown'}#{entry_point.name}"

            candidate = ProviderCandidate(
                name=entry_point.name,
                source=source,
                declared_plugin_api=declared,
                status=ProviderCandidateStatus.PENDING,
            )
            self.register_candidate(candidate)

            if reason is not None:
                candidate.status = ProviderCandidateStatus.SKIPPED
                candidate.reason = reason
                logger.warning(
                    "provider_skipped",
                    provider=entry_point.name,
                    reason=reason,
                    declared=declared,
                    expected=PLUGIN_API_VERSION,
                )
                continue

            try:
                provider_class = entry_point.load()
                upstream_config = next(
                    (
                        u
                        for u in settings.upstreams
                        if canonical_provider_type(u.type) == entry_point.name
                    ),
                    None,
                )
                if upstream_config is None:
                    candidate.status = ProviderCandidateStatus.SKIPPED
                    candidate.reason = "no_config"
                    logger.warning(
                        "provider_no_config",
                        provider=entry_point.name,
                        configured_types=[u.type for u in settings.upstreams],
                    )
                    continue

                provider = provider_class(upstream_config.model_dump())
                candidate.id = provider.id
                candidate.status = ProviderCandidateStatus.LOADED
                core_registry.register(
                    provider,
                    default=upstream_config.default,
                    search_target=upstream_config.search_target,
                    timeout=upstream_config.timeout,
                )
                logger.info("provider_loaded", provider=entry_point.name)
            except Exception as exc:  # noqa: BLE001 — изоляция загрузки, не роняем старт
                candidate.status = ProviderCandidateStatus.FAILED
                candidate.reason = "load_failed"
                candidate.error = str(exc)
                logger.error(
                    "provider_load_failed",
                    provider=entry_point.name,
                    error=str(exc),
                )
