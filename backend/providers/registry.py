"""Provider registry: one active adapter per category, gated by tier, live mode and keys.

Rules (D-009, spec §06):
- `mock` adapters are always enabled.
- `paid` adapters need `YOUAGENT_LIVE_MODE=true` **and** their key in the environment.
  Otherwise the category is disabled and asking for it raises `provider_disabled`.
  Nothing is ever substituted silently: fallbacks are explicit configuration.
- An entry naming an adapter implementation that does not exist fails at startup.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from backend.budget.pricing import Pricing
from backend.core.errors import ProviderDisabledError, ValidationFailedError
from backend.core.settings import Settings
from backend.domain.enums import ProviderTier
from backend.editing.proc import MediaTools
from backend.providers.base import (
    AlignmentRequest,
    AlignmentResult,
    ImageRequest,
    LLMRequest,
    LLMResult,
    MediaResult,
    ProviderAdapter,
    ProviderCategory,
    SearchRequest,
    SearchResult,
    TTSRequest,
    VideoRequest,
)
from backend.providers.config import ProviderEntry, ProvidersConfig, load_providers_config
from backend.providers.mock.common import AdapterContext
from backend.providers.mock.image import MockImage
from backend.providers.mock.llm import MockLLM
from backend.providers.mock.search import MockSearch
from backend.providers.mock.transcription import MockTranscription
from backend.providers.mock.tts import MockTTS
from backend.providers.mock.video import MockVideo

AdapterFactory = Callable[[str, ProviderEntry, AdapterContext], Any]

ADAPTER_FACTORIES: Mapping[str, AdapterFactory] = {
    "mock.llm": MockLLM,
    "mock.search": MockSearch,
    "mock.image": MockImage,
    "mock.video": MockVideo,
    "mock.tts": MockTTS,
    "mock.transcription": MockTranscription,
}


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    category: ProviderCategory
    name: str
    tier: ProviderTier
    model: str
    enabled: bool
    reason: str | None


class ProviderRegistry:
    def __init__(
        self,
        config: ProvidersConfig,
        *,
        live_mode: bool,
        context: AdapterContext,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self._live_mode = live_mode
        self._context = context
        self._env = os.environ if env is None else env
        self._adapters: dict[ProviderCategory, Any] = {}
        for name, entry in config.providers.items():
            if entry.adapter not in ADAPTER_FACTORIES:
                raise ValidationFailedError(
                    f"Provider {name!r} names an unknown adapter {entry.adapter!r}."
                )

    @classmethod
    def from_settings(cls, settings: Settings) -> ProviderRegistry:
        return cls(
            load_providers_config(settings.providers_config_path),
            live_mode=settings.live_mode,
            context=AdapterContext(media_tools=MediaTools.from_settings(settings)),
        )

    @property
    def retry_margin_pct(self) -> int:
        return self.config.budget.retry_margin_pct

    def entry(self, category: ProviderCategory) -> tuple[str, ProviderEntry]:
        name = self.config.active[category]
        return name, self.config.providers[name]

    def pricing(self, category: ProviderCategory) -> Pricing:
        return self.entry(category)[1].pricing

    def status(self, category: ProviderCategory) -> ProviderStatus:
        name, entry = self.entry(category)
        reason: str | None = None
        if entry.tier == ProviderTier.PAID:
            if not self._live_mode:
                reason = "Live mode is off (YOUAGENT_LIVE_MODE=false)."
            elif not self._env.get(entry.key_env or ""):
                reason = f"The API key variable {entry.key_env} is not set."
        return ProviderStatus(
            category=category,
            name=name,
            tier=entry.tier,
            model=entry.model,
            enabled=reason is None,
            reason=reason,
        )

    def _adapter(self, category: ProviderCategory) -> Any:
        status = self.status(category)
        if not status.enabled:
            raise ProviderDisabledError(
                f"The {category.value} provider {status.name!r} is disabled: {status.reason}",
                details={"category": category.value, "provider": status.name},
            )
        if category not in self._adapters:
            name, entry = self.entry(category)
            self._adapters[category] = ADAPTER_FACTORIES[entry.adapter](name, entry, self._context)
        return self._adapters[category]

    def llm(self) -> ProviderAdapter[LLMRequest, LLMResult]:
        return cast("ProviderAdapter[LLMRequest, LLMResult]", self._adapter(ProviderCategory.LLM))

    def search(self) -> ProviderAdapter[SearchRequest, SearchResult]:
        return cast(
            "ProviderAdapter[SearchRequest, SearchResult]", self._adapter(ProviderCategory.SEARCH)
        )

    def image(self) -> ProviderAdapter[ImageRequest, MediaResult]:
        return cast(
            "ProviderAdapter[ImageRequest, MediaResult]", self._adapter(ProviderCategory.IMAGE)
        )

    def video(self) -> ProviderAdapter[VideoRequest, MediaResult]:
        return cast(
            "ProviderAdapter[VideoRequest, MediaResult]", self._adapter(ProviderCategory.VIDEO)
        )

    def tts(self) -> ProviderAdapter[TTSRequest, MediaResult]:
        return cast("ProviderAdapter[TTSRequest, MediaResult]", self._adapter(ProviderCategory.TTS))

    def transcription(self) -> ProviderAdapter[AlignmentRequest, AlignmentResult]:
        return cast(
            "ProviderAdapter[AlignmentRequest, AlignmentResult]",
            self._adapter(ProviderCategory.TRANSCRIPTION),
        )
