"""`config/providers.yaml`: model IDs, tiers, prices and options per provider (D-009).

No secrets live here: a paid provider names the environment variable that holds its key
(`key_env`), and the key itself stays in `.env`. The file is validated strictly at load
time, so a typo fails startup with a clear message instead of misrouting a paid call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from backend.budget.pricing import Pricing
from backend.core.errors import ValidationFailedError
from backend.domain.enums import ProviderTier
from backend.providers.base import ProviderCategory

SCHEMA_VERSION = 1
_MAX_CONFIG_BYTES = 256 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Timeouts(_Strict):
    request_s: float = Field(default=60.0, gt=0, le=600)
    poll_interval_s: float = Field(default=2.0, gt=0, le=60)
    poll_timeout_s: float = Field(default=600.0, gt=0, le=3600)
    max_attempts: int = Field(default=3, ge=1, le=10)


class ProviderEntry(_Strict):
    category: ProviderCategory
    adapter: str = Field(pattern=r"^[a-z]+\.[a-z_]+$")
    tier: ProviderTier
    model: str = Field(min_length=1, max_length=128)
    pricing: Pricing
    key_env: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{2,63}$")
    timeouts: Timeouts = Timeouts()
    options: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _paid_needs_key(self) -> Self:
        if self.tier == ProviderTier.PAID and not self.key_env:
            raise ValueError("a paid provider must name its key_env")
        if self.tier != ProviderTier.PAID and self.key_env:
            raise ValueError("only paid providers take a key_env")
        return self


class BudgetConfig(_Strict):
    retry_margin_pct: int = Field(default=20, ge=0, le=200)


class ProvidersConfig(_Strict):
    schema_version: int
    budget: BudgetConfig = BudgetConfig()
    active: dict[ProviderCategory, str]
    providers: dict[str, ProviderEntry]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version {self.schema_version}")
        missing = set(ProviderCategory) - set(self.active)
        if missing:
            raise ValueError(f"no active provider for: {sorted(c.value for c in missing)}")
        for category, name in self.active.items():
            entry = self.providers.get(name)
            if entry is None:
                raise ValueError(f"active {category.value} provider {name!r} is not defined")
            if entry.category != category:
                raise ValueError(f"provider {name!r} is not a {category.value} provider")
        return self


def load_providers_config(path: Path) -> ProvidersConfig:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValidationFailedError(
            f"Cannot read the providers config at {path}: {exc.strerror}."
        ) from exc
    if len(raw) > _MAX_CONFIG_BYTES:
        raise ValidationFailedError("The providers config file is too large.")
    try:
        data = yaml.safe_load(raw)
        return ProvidersConfig.model_validate(data)
    except yaml.YAMLError as exc:
        raise ValidationFailedError(f"The providers config is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        raise ValidationFailedError(
            f"The providers config is invalid: {exc.error_count()} error(s).",
            details={"errors": exc.errors(include_url=False, include_input=False)},
        ) from exc
