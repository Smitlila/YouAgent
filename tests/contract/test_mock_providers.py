"""Contract tests: every mock provider honours the vendor-neutral provider protocol.

Each adapter is driven through `run_job` exactly as the workflow drives it, and its output
must be what the agents and later stages rely on: schema-valid structured LLM output,
real media files with the declared dimensions and durations, and exact word timings.
Real adapters (M4) must pass the same contract with recorded fixtures.
"""

from __future__ import annotations

import io
import json
import subprocess
import wave
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from backend.agents.base import AgentTools
from backend.agents.research import research_topic
from backend.agents.script import ClaimRef, ScriptInput, full_narration, write_script
from backend.agents.storyboard import StoryboardInput, plan_storyboard
from backend.agents.strategy import StrategyInput, choose_topic
from backend.editing.proc import MediaTools
from backend.providers.base import (
    AlignmentRequest,
    ImageRequest,
    LLMRequest,
    ProviderAdapter,
    ProviderCategory,
    ProviderError,
    ProviderErrorKind,
    SearchRequest,
    TTSRequest,
    VideoRequest,
)
from backend.providers.config import Timeouts, load_providers_config
from backend.providers.mock.common import AdapterContext
from backend.providers.registry import ProviderRegistry
from backend.providers.runner import run_job

ROOT = Path(__file__).resolve().parents[2]
TOOLS = MediaTools(ffmpeg="ffmpeg", timeout_s=120)
TIMEOUTS = Timeouts(poll_interval_s=0.01, poll_timeout_s=60)


@pytest.fixture(scope="module")
def registry() -> ProviderRegistry:
    return ProviderRegistry(
        load_providers_config(ROOT / "config" / "providers.yaml"),
        live_mode=False,
        context=AdapterContext(media_tools=TOOLS),
    )


def call(adapter, request, workdir: Path, key: str = "k"):  # type: ignore[no-untyped-def]
    return run_job(
        adapter,
        request,
        idempotency_key=key,
        workdir=workdir,
        timeouts=TIMEOUTS,
        on_submitted=lambda job: None,
    )


def tools_for(registry: ProviderRegistry, workdir: Path) -> AgentTools:
    return AgentTools(
        llm=lambda r: call(registry.llm(), r, workdir),
        search=lambda r: call(registry.search(), r, workdir),
    )


def test_every_mock_is_labelled_mock(registry: ProviderRegistry) -> None:
    for status in [registry.status(c) for c in ProviderCategory]:
        assert status.tier == "mock"
        assert status.name.startswith("mock-")
        assert status.enabled
    adapters: list[ProviderAdapter[Any, Any]] = [
        registry.llm(),
        registry.search(),
        registry.image(),
        registry.video(),
        registry.tts(),
        registry.transcription(),
    ]
    for adapter, category in zip(adapters, ProviderCategory, strict=True):
        caps = adapter.capabilities()
        assert (caps.category, caps.tier) == (category, "mock")


def test_mock_llm_output_satisfies_every_agent_schema(
    registry: ProviderRegistry, tmp_path: Path
) -> None:
    tools = tools_for(registry, tmp_path)
    topic = choose_topic(
        tools,
        StrategyInput(
            prompt="Two science Shorts",
            niche="science",
            style="cinematic",
            language="en",
            existing_titles=(),
            pick_index=0,
            seed=7,
        ),
    )
    research = research_topic(tools, topic=topic.title, language="en", seed=7)
    supported = [c for c in research.claims if c.supported]
    assert len(supported) >= 2
    sources = {s.ref: s for s in research.sources}
    for claim in supported:  # every supported claim is quoted from its source
        assert claim.evidence_quote in sources[claim.source_ref].content
    assert all(s.url.startswith("https://demo-corpus.youagent.invalid/") for s in sources.values())

    claims = tuple(ClaimRef(ref=c.ref, text=c.text) for c in supported)
    script = write_script(
        tools,
        ScriptInput(
            topic=topic.title,
            claims=claims,
            target_seconds=45,
            style="cinematic",
            language="en",
            seed=7,
        ),
    )
    assert set(script.claim_refs) <= {c.ref for c in claims}
    narration = full_narration(script.hook, script.body, script.payoff)
    board = plan_storyboard(
        tools,
        StoryboardInput(
            narration=narration, claims=claims, target_seconds=45, style="cinematic", seed=7
        ),
    )
    assert " ".join(s.narration for s in board.scenes) == narration


def test_mock_llm_is_deterministic_and_refuses_unknown_tasks(
    registry: ProviderRegistry, tmp_path: Path
) -> None:
    tools = tools_for(registry, tmp_path)
    data = StrategyInput(
        prompt="p",
        niche="science",
        style=None,
        language="en",
        existing_titles=(),
        pick_index=0,
        seed=3,
    )
    assert choose_topic(tools, data) == choose_topic(tools, data)
    request = LLMRequest(task="unknown.task", system="s", prompt="p", output_schema={})
    with pytest.raises(ProviderError) as raised:
        call(registry.llm(), request, tmp_path)
    assert raised.value.kind == ProviderErrorKind.PERMANENT


def test_mock_search_ranks_the_fictional_corpus(registry: ProviderRegistry, tmp_path: Path) -> None:
    result = call(
        registry.search(), SearchRequest(query="Tessaly glass tides", max_results=3), tmp_path
    )
    assert len(result.hits) == 3
    assert all(h.url.startswith("https://demo-corpus.youagent.invalid/") for h in result.hits)
    assert any("glass" in h.title.lower() or "tide" in h.title.lower() for h in result.hits)
    assert all(h.license_note and h.content for h in result.hits)
    assert result.usage.quantities == {"request": 1}


def test_mock_image_is_a_deterministic_badged_png(
    registry: ProviderRegistry, tmp_path: Path
) -> None:
    request = ImageRequest(
        prompt="cinematic. a glass tide",
        width=1080,
        height=1920,
        seed=5,
        style="cinematic",
        caption="Glass tides",
    )
    (tmp_path / "a").mkdir()
    first = call(registry.image(), request, tmp_path / "a")
    data = first.path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        assert image.size == (1080, 1920)
        assert image.format == "PNG"
    (tmp_path / "b").mkdir()
    again = call(registry.image(), request, tmp_path / "b")
    assert again.path.read_bytes() == data
    assert (first.mime_type, first.width, first.height) == ("image/png", 1080, 1920)


def test_mock_tts_timings_match_the_audio_and_the_aligner_agrees(
    registry: ProviderRegistry, tmp_path: Path
) -> None:
    text = "Octopuses have three hearts, and two of them stop when they swim."
    audio = call(registry.tts(), TTSRequest(text=text), tmp_path)
    with wave.open(str(audio.path)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth()) == (1, 2)
        duration_ms = wav.getnframes() * 1000 // wav.getframerate()
    assert audio.duration_ms == duration_ms
    assert audio.word_timings is not None
    words = audio.word_timings
    assert [w.text for w in words] == text.split()
    assert all(a.end_ms <= b.start_ms for a, b in pairwise(words))
    assert words[-1].end_ms <= duration_ms

    aligned = call(
        registry.transcription(), AlignmentRequest(audio=audio.path, transcript=text), tmp_path
    )
    assert aligned.words == words
    assert aligned.duration_ms == duration_ms
    with pytest.raises(ProviderError, match="does not match"):
        call(
            registry.transcription(),
            AlignmentRequest(audio=audio.path, transcript=text + " " + text),
            tmp_path,
        )
    not_audio = tmp_path / "x.wav"
    not_audio.write_bytes(b"not a wav")
    with pytest.raises(ProviderError, match="not a readable WAV"):
        call(registry.transcription(), AlignmentRequest(audio=not_audio, transcript=text), tmp_path)


def test_mock_video_is_an_h264_clip_of_the_requested_length(
    registry: ProviderRegistry, tmp_path: Path
) -> None:
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1080, 1920), (40, 80, 120)).save(frame)
    request = VideoRequest(
        prompt="pan", first_frame=frame, duration_s=2, width=1080, height=1920, seed=1
    )
    clip = call(registry.video(), request, tmp_path)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name,width,height,pix_fmt:format=duration", "-of", "json", str(clip.path)],
        capture_output=True, check=True, timeout=60, shell=False,
    )  # fmt: skip
    info = json.loads(probe.stdout)
    stream = info["streams"][0]
    assert (stream["codec_name"], stream["width"], stream["height"], stream["pix_fmt"]) == (
        "h264",
        1080,
        1920,
        "yuv420p",
    )
    assert abs(float(info["format"]["duration"]) - 2.0) < 0.1
    assert clip.usage.quantities == {"second": 2}
    missing = request.model_copy(update={"first_frame": tmp_path / "missing.png"})
    with pytest.raises(ProviderError, match="first frame is missing"):
        call(registry.video(), missing, tmp_path)
