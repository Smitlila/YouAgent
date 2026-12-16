"""Pricing model for provider calls (D-014). Integer arithmetic only: no floats for money.

A price is a list of components (one per billable unit). For each component the quantity
is rounded up to its `increment` (for example per-second billing, or 5-second clips), then
charged at `rate_micro_usd` per `per` units, rounding the result up. A call costs at least
`minimum_charge_micro_usd`. Prices in another currency need a configured FX rate (with a
safety margin); without one the price is unknown and the call is blocked.

Rates are in micro-units of the pricing currency, so "$4 per million input tokens" is
`{unit: input_token, rate_micro_usd: 4000000, per: 1000000}`.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.core.errors import PricingUnknownError

_PPM = 1_000_000
_BASIS_POINTS = 10_000


class PriceUnit(StrEnum):
    # Billing units, not credentials (ruff S105 / bandit B105 false positives).
    INPUT_TOKEN = "input_token"  # noqa: S105  # nosec B105
    OUTPUT_TOKEN = "output_token"  # noqa: S105  # nosec B105
    SECOND = "second"
    IMAGE = "image"
    CHARACTER = "character"
    REQUEST = "request"


Usage = Mapping[PriceUnit, int]


def ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


class PriceComponent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit: PriceUnit
    rate_micro_usd: int = Field(ge=0)
    per: int = Field(default=1, ge=1)
    increment: int = Field(default=1, ge=1)

    def cost(self, quantity: int) -> int:
        if quantity <= 0:
            return 0
        billed = ceil_div(quantity, self.increment) * self.increment
        return ceil_div(billed * self.rate_micro_usd, self.per)


class Pricing(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    components: tuple[PriceComponent, ...] = Field(min_length=1)
    minimum_charge_micro_usd: int = Field(default=0, ge=0)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    # USD per one unit of `currency`, in parts per million; required unless currency is USD.
    fx_rate_ppm: int | None = Field(default=None, gt=0)
    fx_margin_bp: int = Field(default=0, ge=0, le=5_000)

    @model_validator(mode="after")
    def _unique_units(self) -> Self:
        units = [c.unit for c in self.components]
        if len(units) != len(set(units)):
            raise ValueError("each price unit may appear only once")
        return self

    def cost_micro_usd(self, usage: Usage) -> int:
        """Exact cost of `usage`; unknown units or a missing FX rate raise `pricing_unknown`."""
        by_unit = {c.unit: c for c in self.components}
        amount = 0
        for unit, quantity in usage.items():
            if quantity < 0:
                raise ValueError("usage quantities must be non-negative")
            component = by_unit.get(unit)
            if component is None:
                if quantity == 0:
                    continue
                raise PricingUnknownError(
                    f"No price is configured for unit {unit.value!r}.",
                    details={"unit": unit.value},
                )
            amount += component.cost(quantity)
        amount = max(amount, self.minimum_charge_micro_usd)
        if self.currency == "USD":
            return amount
        if self.fx_rate_ppm is None:
            raise PricingUnknownError(
                f"No exchange rate is configured for {self.currency}.",
                details={"currency": self.currency},
            )
        return ceil_div(
            amount * self.fx_rate_ppm * (_BASIS_POINTS + self.fx_margin_bp), _PPM * _BASIS_POINTS
        )


def with_retry_margin(amount_micro_usd: int, retry_margin_pct: int) -> int:
    """Reserve extra for retries (D-014): the estimate plus a percentage, rounded up."""
    return ceil_div(amount_micro_usd * (100 + retry_margin_pct), 100)
