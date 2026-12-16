"""Script agent: hook, narrative and payoff built only on supported claims (spec §04)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from backend.agents.base import UNTRUSTED_DATA_RULE, AgentTools, data_block, words_for_seconds
from backend.agents.schemas import ScriptProposal
from backend.agents.structured import generate_structured, schema_of
from backend.providers.base import LLMRequest

SYSTEM = (
    "You are the script agent of a YouTube Shorts studio. Write an original narration with "
    "a compelling but honest hook, a clear narrative and a payoff. Use only the supported "
    "claims provided and list the refs of the claims you used. No misleading hooks, no "
    "invented facts. " + UNTRUSTED_DATA_RULE
)
LENGTH_TOLERANCE = 0.4  # ±40 % of the target word count


class ClaimRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    ref: str
    text: str


class ScriptInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    topic: str
    claims: tuple[ClaimRef, ...]
    target_seconds: int
    style: str | None
    language: str
    seed: int


class ScriptDraft(BaseModel):
    model_config = ConfigDict(frozen=True)

    hook: str
    body: str
    payoff: str
    claim_refs: tuple[str, ...]
    word_count: int
    est_seconds: float

    @property
    def narration(self) -> str:
        return full_narration(self.hook, self.body, self.payoff)


def full_narration(hook: str, body: str, payoff: str) -> str:
    """The exact text narrated in a single pass (D-011)."""
    return " ".join(" ".join(part.split()) for part in (hook, body, payoff))


def write_script(tools: AgentTools, data: ScriptInput) -> ScriptDraft:
    target_words = words_for_seconds(data.target_seconds)
    known = {c.ref for c in data.claims}
    request = LLMRequest(
        task="script.write",
        system=SYSTEM,
        prompt=(
            f"Topic: {data.topic}\nLanguage: {data.language}\n"
            f"Style: {data.style or 'not set'}\n"
            f"Length: about {target_words} words ({data.target_seconds} seconds spoken).\n"
            + data_block("claims", [c.model_dump() for c in data.claims])
        ),
        output_schema=schema_of(ScriptProposal),
        max_output_tokens=1500,
        context={
            "topic": data.topic,
            "claims": [c.model_dump() for c in data.claims],
            "target_words": target_words,
            "style": data.style,
            "language": data.language,
            "seed": data.seed,
        },
    )

    def check(value: ScriptProposal) -> list[str]:
        problems = [f"unknown claim ref {ref!r}" for ref in value.claim_refs if ref not in known]
        words = len(full_narration(value.hook, value.body, value.payoff).split())
        low = int(target_words * (1 - LENGTH_TOLERANCE))
        high = int(target_words * (1 + LENGTH_TOLERANCE))
        if not low <= words <= high:
            problems.append(f"narration has {words} words; it must have {low}-{high}")
        return problems

    proposal = generate_structured(tools.llm, request, ScriptProposal, check=check)
    words = len(full_narration(proposal.hook, proposal.body, proposal.payoff).split())
    return ScriptDraft(
        hook=proposal.hook,
        body=proposal.body,
        payoff=proposal.payoff,
        claim_refs=tuple(dict.fromkeys(proposal.claim_refs)),
        word_count=words,
        est_seconds=round(words / 2.5, 1),
    )
