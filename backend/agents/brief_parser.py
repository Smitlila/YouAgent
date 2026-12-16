"""Rule-based brief parser (mock tier; the LLM parser arrives with real providers in M4).

Turns a request such as "Create two original science Shorts for tomorrow, using a
cinematic style and a $5 total cap." into brief fields. Anything it does not recognise
falls back to the channel's defaults, and `defaults_used` says which, so the preview shows
the owner exactly what was assumed. It never executes anything: it only reads text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from backend.core.errors import ValidationFailedError
from backend.domain.brief import ParsedBrief

_NUMBERS = {
    "one": 1, "a": 1, "an": 1, "single": 1, "two": 2, "couple": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}  # fmt: skip
_COUNT = re.compile(
    r"\b(?P<n>\d{1,2}|one|a|an|single|two|three|four|five|six|seven|eight|nine|ten)"
    r"\s+(?P<words>(?:[\w-]+\s+){0,3}?)(?:youtube\s+)?(?:shorts?|videos?|clips?)\b",
    re.IGNORECASE,
)
# fmt: off
_NOT_NICHE = frozenset({
    "original", "new", "short", "quick", "fun", "cool", "great", "engaging", "viral",
    "daily", "vertical", "more", "fresh", "second", "seconds", "sec", "secs", "minute",
    "minutes", "long",
})
# fmt: on
_STYLE = re.compile(
    r"\b(?:using|in|with)\s+an?\s+(?P<style>[a-z][\w -]{1,40}?)\s+(?:style|look|aesthetic)\b",
    re.IGNORECASE,
)
_MONEY = r"\$\s?(?P<amount>\d{1,6}(?:\.\d{1,2})?)"
_BUDGETS = (
    re.compile(
        rf"{_MONEY}\s*(?:usd\s*)?(?:total\s*)?(?:cap|budget|limit|max(?:imum)?)\b", re.IGNORECASE
    ),
    re.compile(
        rf"\b(?:under|max(?:imum)?|budget\s+of|cap\s+of|limit\s+of|up\s+to)\s*{_MONEY}",
        re.IGNORECASE,
    ),
)
_DURATION = re.compile(
    r"\b(?P<seconds>\d{2,3})\s*(?:-|\s)?(?:seconds?|secs?|s)\b(?!\w)", re.IGNORECASE
)
_MINUTE = re.compile(r"\b(?:one|1|a)\s*(?:-|\s)?minute\b", re.IGNORECASE)
_ABOUT = re.compile(
    r"\babout\s+(?P<topic>[^.,;!?]{3,80}?)"
    r"(?=\s+(?:in|by|for|under|using|with|on|before|and)\b|[.,;!?]|$)",
    re.IGNORECASE,
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DEADLINE = re.compile(
    r"\b(?:(?P<rel>today|tonight|tomorrow)"
    r"|(?:by|on|for|before)\s+(?:next\s+)?(?P<day>" + "|".join(_WEEKDAYS) + r")"
    r"|in\s+(?P<days>\d{1,2})\s+days?)\b",
    re.IGNORECASE,
)
_LANGUAGES = {
    "english": "en", "spanish": "es", "french": "fr", "german": "de", "italian": "it",
    "portuguese": "pt", "hindi": "hi", "japanese": "ja", "korean": "ko", "dutch": "nl",
}  # fmt: skip
_LANGUAGE = re.compile(r"\bin\s+(?P<lang>" + "|".join(_LANGUAGES) + r")\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class BriefDefaults:
    niche: str | None
    language: str
    target_seconds: int
    style: str | None
    timezone: str


def _money_to_micro_usd(raw: str) -> int:
    try:
        return int((Decimal(raw) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
    except InvalidOperation as exc:  # pragma: no cover - the regex only admits digits
        raise ValidationFailedError("Unreadable budget amount.") from exc


def _end_of_day(day: datetime, tz: ZoneInfo) -> datetime:
    local = datetime.combine(day.date(), time(23, 59, 59), tzinfo=tz)
    return local.astimezone(ZoneInfo("UTC"))


def _deadline(match: re.Match[str], now: datetime, tz: ZoneInfo) -> datetime:
    local_now = now.astimezone(tz)
    if rel := match.group("rel"):
        offset = 1 if rel.lower() == "tomorrow" else 0
        return _end_of_day(local_now + timedelta(days=offset), tz)
    if days := match.group("days"):
        return _end_of_day(local_now + timedelta(days=int(days)), tz)
    target = _WEEKDAYS.index(match.group("day").lower())
    ahead = (target - local_now.weekday()) % 7 or 7
    return _end_of_day(local_now + timedelta(days=ahead), tz)


def _count_and_niche(text: str) -> tuple[int | None, str | None]:
    """`count` and the descriptor words before "Shorts" ("two science Shorts")."""
    match = _COUNT.search(text)
    if match is None:
        about = _ABOUT.search(text)
        return None, about.group("topic").strip().lower()[:200] if about else None
    raw = match.group("n").lower()
    count = int(raw) if raw.isdigit() else _NUMBERS[raw]
    descriptors = [
        w
        for w in match.group("words").lower().split()
        if w not in _NOT_NICHE and not any(ch.isdigit() for ch in w)
    ]
    if descriptors:
        return count, " ".join(descriptors)
    about = _ABOUT.search(text)  # an explicit topic beats the channel default
    return count, about.group("topic").strip().lower()[:200] if about else None


def _budget(text: str) -> int | None:
    for pattern in _BUDGETS:
        if m := pattern.search(text):
            return _money_to_micro_usd(m.group("amount"))
    return None


def _target_seconds(text: str) -> int | None:
    if m := _DURATION.search(text):
        return int(m.group("seconds"))
    return 60 if _MINUTE.search(text) else None


def parse_brief(prompt: str, *, defaults: BriefDefaults, now: datetime) -> ParsedBrief:
    text = " ".join(prompt.split())
    if len(text) < 3:
        raise ValidationFailedError("The request is too short to plan a Short.")
    if len(text) > 2000:
        raise ValidationFailedError("The request is too long (2000 characters at most).")

    count, niche = _count_and_niche(text)
    style = m.group("style").strip().lower() if (m := _STYLE.search(text)) else None
    budget = _budget(text)
    target = _target_seconds(text)
    language = _LANGUAGES[m.group("lang").lower()] if (m := _LANGUAGE.search(text)) else None
    deadline = _DEADLINE.search(text)
    found = {
        "count": count, "niche": niche, "style": style, "budget_limit": budget,
        "target_seconds": target, "language": language, "deadline": deadline,
    }  # fmt: skip

    count = 1 if count is None else count
    if not 1 <= count <= 10:
        raise ValidationFailedError("A brief can create between 1 and 10 Shorts.")
    target = defaults.target_seconds if target is None else target
    if not 15 <= target <= 180:
        raise ValidationFailedError("Target length must be between 15 and 180 seconds.")

    return ParsedBrief(
        prompt=text,
        niche=defaults.niche if niche is None else niche,
        language=language or defaults.language,
        target_seconds=target,
        count=count,
        style=defaults.style if style is None else style,
        budget_limit_micro_usd=budget,
        deadline=_deadline(deadline, now, ZoneInfo(defaults.timezone)) if deadline else None,
        defaults_used=tuple(name for name, value in found.items() if value is None),
    )
