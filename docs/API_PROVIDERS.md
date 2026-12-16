# YouAgent — AI Providers, Integrations, Pricing and Fallbacks

Prices were checked on **2026-12-15**. Each figure is marked:
- ✅ **verified**: read on the provider's official page that day.
- ⚠️ **unverified**: secondary sources only, or the official page did not render. Re-check before going live.

All prices live in `config/providers.yaml`, not in code. Unknown pricing **blocks** the call (DECISIONS D-014).

## 1. Mode model

| Tier | Behaviour |
|---|---|
| `mock` (default) | Every category uses a deterministic local mock adapter. $0. Real playable MP4 output. UI shows a **MOCK** badge on every asset, render and metric. |
| `local` | Real output at $0 with no credentials, running in our containers (Kokoro TTS, faster-whisper). It can be enabled without live mode. |
| `paid` | Enabled only when `YOUAGENT_LIVE_MODE=true` **and** the owner has approved a budget. Each category is enabled separately, and only when its key is present. |

A missing key → adapter `disabled` (status shown in Settings → Providers). There is **no** silent fallback to another paid provider. Fallback chains are explicit, and each hop is budget-checked.

## 2. Provider matrix

### LLM (research synthesis, scripting, storyboard, QA/SEO, strategy)
| Provider | Model ID | Price per 1M tokens (input / output) | Status |
|---|---|---|---|
| Anthropic | `claude-opus-5-5` (**default**) | $4.00 / $20.00, cache reads $0.20 | ✅ (Anthropic model table, 2026-11) |
| Anthropic | `claude-sonnet-5-5` | $2.00 / $10.00, cache reads $0.10 | ✅ |
| Anthropic | `claude-haiku-5-5` | $0.10 / $0.50 (≤100K-token prompts) | ✅ |

Implementation notes (current API surface):
- Official `anthropic` Python SDK. Use `thinking: {type: "adaptive"}` and set `output_config.effort` per stage. The Opus 5.5 default effort is `medium`, so set it explicitly.
- Structured JSON comes from `output_config.format` / `client.messages.parse()`. No assistant prefill, which these models reject. No forced `tool_choice` `any`/`tool`, which Opus 5.5 rejects.
- Do not send `temperature` / `top_p` / `top_k`. They are rejected on current models.
- Handle `stop_reason == "refusal"`. Server-side fallbacks (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`) are on by default and can be turned off in config.
- Prompt caching on the stable system and style-guide prefix.
- Credentials: `ANTHROPIC_API_KEY` in `.env`. For local experiments, `ant auth login` also works.

### Search / research sources
| Source | Price | Status | Notes |
|---|---|---|---|
| Anthropic web search tool (`web_search_20260318`) | per-search fee, plus tokens | ⚠️ fee not verified today | Returns real URLs and page titles, which are stored as `sources` with the retrieval date |
| Wikipedia / Wikimedia REST API | free | ✅ free public API (User-Agent with a generic contact required) | Background facts |
| Owner-approved RSS feeds | free | n/a | Configured per channel |
| YouTube Data API `search.list` | quota (separate bucket, 100 per day default) | ⚠️ re-check quota page | Trend signals only, with an authorized key |

No scraping of prohibited endpoints. Fetched text is untrusted data.

### Image (stills for animated scenes, first frames for video)
| Provider | Model | Price | Status |
|---|---|---|---|
| Black Forest Labs | FLUX.2 [pro] / [klein], FLUX 3 Image | 1 credit = $0.01. Per-image prices depend on resolution, reported at about $0.014–$0.05 | ⚠️ the official rate card did not render. Verify at bfl.ai/pricing |
| Runway API | `gen4_image` | 5 credits (720p) / 8 credits (1080p) = $0.05 / $0.08 | ✅ |
| Runway API | `gemini_image3.1_flash` | 7 credits at 1K = $0.07 | ✅ |

Default: FLUX (cheapest, a spec candidate) **after** price verification. Fallback: Runway `gen4_image`.

### Video (image-to-video for about 40% of runtime)
| Provider | Model | Price | Status |
|---|---|---|---|
| Runway API | `gen4_turbo` (**default**) | 5 credits per second = **$0.05/s** (1 credit = $0.01) | ✅ |
| Runway API | `gen4.5` | 12 credits per second = $0.12/s | ✅ |
| Runway API | `veo3.1_fast` | 10 credits per second without audio | ✅ |
| Runway API | `wan3` | 5 / 10 / 20 credits per second (480p / 720p / 1080p) | ✅ |

`gen4_turbo` image-to-video supports a 720:1280 ratio and 5 s or 10 s durations (third-party docs, ⚠️ confirm against Runway's API reference in M4). Output is 720p and is upscaled to 1080×1920, which is a documented quality limitation. Runway API credits are **separate** from Runway app subscriptions. A minimum top-up may apply (reported as $10, ⚠️). Clips are upscaled or cropped to 1080×1920 in FFmpeg. Async jobs are polled with timeouts, and the provider task ID is persisted before polling starts.

### Narration (TTS)
| Provider | Model | Price | Status |
|---|---|---|---|
| Kokoro-82M (local tier, **default**) | hexgrad/Kokoro-82M weights, `kokoro` 0.9.4 (requires Python <3.13) | $0. CPU in the worker container | ✅ Apache-2.0 (some training data is CC BY: keep attribution in NOTICE) |
| ElevenLabs API | Flash / Turbo | $0.04 per 1K characters | ✅ |
| ElevenLabs API | Multilingual v2 / v3 | $0.08 per 1K characters | ✅ |

ElevenLabs commercial rights require a paid plan (Starter is $6/mo per the official page). Check the exact TTS licence terms before use (⚠️). **No voice cloning** without documented permission. The default is the built-in stock voices only.

### Alignment / transcription
| Provider | Price | Status |
|---|---|---|
| faster-whisper (local, **default**) | $0 | ✅ MIT. Word timestamps for captions |

### Storage
**Garage** locally (`dxflrs/garage`, pinned v2.x, region `garage`), or any S3-compatible store remotely, through `boto3` with path-style addressing. MinIO Community Edition was rejected because it is archived and no longer publishes images (DECISIONS D-021).

### Publishing and analytics (Google)
| API | Notes | Status |
|---|---|---|
| YouTube Data API v3 `videos.insert` | Dedicated **Video Uploads** quota bucket, **100 uploads/day** per project by default. Scopes accepted: `youtube.upload` (we request only this for uploads). Resumable upload protocol. | ✅ (reference page, 2026-12-15) |
| Unverified API projects | Uploads from unverified projects created after 2020-07-28 are **locked to private** until the project passes a YouTube API compliance audit | ✅ per Google's quota and compliance audit guide. Re-check during M6 |
| Altered or synthetic content disclosure | `status.containsSyntheticMedia` (boolean) is settable on `videos.insert` (`part=snippet,status`). YouAgent sets it to `true` when generated imagery, video or voice is used | ✅ field exists. ⚠️ confirm YouTube's semantics and policy in M6 |
| Monetization policy | Check YouTube's inauthentic and repetitive content rules before enabling public publishing | ⚠️ verify in M6 |
| YouTube Analytics API | Scope `yt-analytics.readonly`. Metrics at 24h / 72h / 7d | ⚠️ verify the available Shorts metrics in M7 |

Setup (owner, M6): a Google Cloud project, the OAuth consent screen (Testing mode, owner as test user), an OAuth client of type "Web application" with redirect `http://127.0.0.1:8000/api/v1/oauth/google/callback`, and the YouTube Data API v3 and YouTube Analytics API enabled.

## 3. Fallback strategy

| Category | Primary → fallback (each hop opt-in in config, each budget-checked) |
|---|---|
| LLM | Opus 5.5 → (refusal) server-side fallback → step fails with a clear error. Transient errors: SDK retries plus our bounded backoff |
| Search | Anthropic web search → Wikipedia + RSS only (marks claims "low evidence") |
| Image | FLUX → Runway `gen4_image` → reuse an approved library asset → mock placeholder **only in mock mode** |
| Video | Runway `gen4_turbo` → animated still (Ken Burns / Remotion template), always available at $0 |
| TTS | Kokoro → ElevenLabs (if enabled) |
| Publish | No fallback. Ambiguous outcome → `upload_unknown` → reconcile → owner review |

## 4. Error normalization

`ProviderError.kind`: `transient` (retry with backoff and jitter), `rate_limited` (honour `retry-after`), `quota`, `auth`, `policy` (content refused), `permanent` (do not retry), and `unknown_outcome` (reconcile, never blind-retry a paid or upload call).

## 5. Owner setup checklist (live mode)

1. Anthropic: Console account → API key → `ANTHROPIC_API_KEY`. Set a monthly spend limit in the Console as a second safety net.
2. Runway: developer portal → organization → API key → `RUNWAYML_API_SECRET`. Buy a minimal credit top-up (**purchase requires your approval**).
3. BFL: API key → `BFL_API_KEY` (verify prices first).
4. Optional ElevenLabs: `ELEVENLABS_API_KEY` plus a plan with commercial rights.
5. Google: the OAuth client from §2 → `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET`, then connect the channel from Settings.
6. Approve a smoke-test budget (suggested: **$3**) in Settings → Budget before the first live run.
