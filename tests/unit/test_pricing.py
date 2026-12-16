from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from backend.budget.guard import daily_limit
from backend.budget.pricing import (
    PriceComponent,
    PriceUnit,
    Pricing,
    ceil_div,
    with_retry_margin,
)
from backend.core.errors import PricingUnknownError

OPUS = Pricing(
    components=(
        PriceComponent(unit=PriceUnit.INPUT_TOKEN, rate_micro_usd=4_000_000, per=1_000_000),
        PriceComponent(unit=PriceUnit.OUTPUT_TOKEN, rate_micro_usd=20_000_000, per=1_000_000),
    )
)


def test_token_pricing_matches_published_rates() -> None:
    # 41K input + 10K output on Opus 5.5 = $0.164 + $0.20 (docs/COST_ESTIMATION.md)
    usage = {PriceUnit.INPUT_TOKEN: 41_000, PriceUnit.OUTPUT_TOKEN: 10_000}
    assert OPUS.cost_micro_usd(usage) == 364_000


def test_fractional_rates_round_up_to_the_next_micro_dollar() -> None:
    haiku = Pricing(components=(
        PriceComponent(unit=PriceUnit.INPUT_TOKEN, rate_micro_usd=100_000, per=1_000_000),
    ))  # fmt: skip
    assert haiku.cost_micro_usd({PriceUnit.INPUT_TOKEN: 1}) == 1
    assert haiku.cost_micro_usd({PriceUnit.INPUT_TOKEN: 10_000_000}) == 1_000_000


def test_increment_and_minimum_charge() -> None:
    clips = Pricing(
        components=(PriceComponent(unit=PriceUnit.SECOND, rate_micro_usd=50_000, increment=5),),
        minimum_charge_micro_usd=100_000,
    )
    assert clips.cost_micro_usd({PriceUnit.SECOND: 6}) == 500_000  # billed as 10 s
    assert clips.cost_micro_usd({PriceUnit.SECOND: 1}) == 250_000
    assert clips.cost_micro_usd({PriceUnit.SECOND: 0}) == 100_000  # the minimum applies


def test_unpriced_unit_is_unknown_unless_unused() -> None:
    with pytest.raises(PricingUnknownError) as raised:
        OPUS.cost_micro_usd({PriceUnit.IMAGE: 1})
    assert raised.value.details == {"unit": "image"}
    assert OPUS.cost_micro_usd({PriceUnit.IMAGE: 0, PriceUnit.INPUT_TOKEN: 0}) == 0


def test_foreign_currency_needs_an_fx_rate() -> None:
    eur = Pricing(
        components=(PriceComponent(unit=PriceUnit.IMAGE, rate_micro_usd=10_000),), currency="EUR"
    )
    with pytest.raises(PricingUnknownError):
        eur.cost_micro_usd({PriceUnit.IMAGE: 1})
    with_fx = eur.model_copy(update={"fx_rate_ppm": 1_100_000, "fx_margin_bp": 500})
    assert with_fx.cost_micro_usd({PriceUnit.IMAGE: 1}) == 11_550  # 1.10 x 1.05


def test_invalid_pricing_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Pricing(components=())
    with pytest.raises(ValidationError):
        Pricing(
            components=(
                PriceComponent(unit=PriceUnit.IMAGE, rate_micro_usd=1),
                PriceComponent(unit=PriceUnit.IMAGE, rate_micro_usd=2),
            )
        )
    with pytest.raises(ValidationError):
        PriceComponent(unit=PriceUnit.IMAGE, rate_micro_usd=-1)
    with pytest.raises(ValueError, match="non-negative"):
        OPUS.cost_micro_usd({PriceUnit.INPUT_TOKEN: -1})


def test_retry_margin_and_daily_limit_use_integer_math() -> None:
    assert with_retry_margin(1_000_001, 20) == 1_200_002
    assert with_retry_margin(1, 20) == 2
    assert ceil_div(7, 2) == 4
    # $150 in a 31-day month: 150 / 31 x 1.5 = $7.258064 (rounded down)
    assert daily_limit(150_000_000, datetime(2026, 12, 16, tzinfo=UTC)) == 7_258_064
    assert daily_limit(150_000_000, datetime(2027, 2, 1, tzinfo=UTC)) == 8_035_714
