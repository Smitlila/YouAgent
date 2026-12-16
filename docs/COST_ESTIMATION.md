# YouAgent — Cost Estimation

These are planning estimates, **not quotes**. Prices are from `docs/API_PROVIDERS.md` (checked 2026-12-15). ⚠️ marks an unverified figure. The app enforces the real budget at runtime with reservations (DECISIONS D-014), so these estimates set the defaults but do not drive enforcement.

## 1. Operating assumptions (all configurable)
- 2 Shorts per day, about 60 per month, 45 s each, 1080×1920.
- About 40% of runtime as generated video (about 20 s per Short). The rest is animated stills and motion graphics.
- 6 generated stills per Short. Narration about 750 characters.
- 20% retry overhead on paid media. LLM tokens per Short ≈ 41K input + 10K output (output includes adaptive thinking).

## 2. Per-Short cost (live mode, default providers)

| Item | Calculation | Per Short | Per month (60) |
|---|---|---|---|
| Video: Runway gen4_turbo ✅ | 20 s × $0.05 × 1.2 | $1.20 | **$72.00** |
| Images: FLUX ⚠️ | 6 × ~$0.04 × 1.2 | ~$0.29 | **~$17** |
| LLM: Claude Opus 5.5 ✅ | (41K × $4 + 10K × $20) / 1M × 1.2 | $0.44 | **$26** |
| Web search ⚠️ | ~5 searches | ~$0.05 | **~$3** |
| Narration: Kokoro (local) ✅ | — | $0 | **$0** |
| Alignment: faster-whisper (local) ✅ | — | $0 | **$0** |
| Hosting: local Mac | electricity not counted | $0 | **$0** |
| **Total** | | **~$1.98** | **~$118** |
| Contingency left under the $150 cap | | | **~$32** |

### LLM tier choice (owner decision)
| Model | Per Short | Per month | Effect |
|---|---|---|---|
| Claude Opus 5.5 (default) | $0.44 | $26 | Best script and research quality. $6 over the spec's illustrative $20 LLM allowance, offset by $0 voice and hosting |
| Claude Sonnet 5.5 | $0.22 | $13 | Within the allowance. Strong quality |
| Mixed: Sonnet 5.5 for research and storyboard, Opus 5.5 for the script and QA | ~$0.30 | ~$18 | Middle option |
| Claude Haiku 5.5 | ~$0.01 | <$1 | Lowest cost. Expect weaker scripts |

Prompt caching of the stable system and style prefix should cut input costs further (cache reads are $0.20/M on Opus 5.5). The saving is measured after M4 and not counted above.

### Compared with the spec's illustrative allocation
| Spec line | Spec | This plan |
|---|---|---|
| Video generation | $80 | $72 |
| LLM | $20 | $26 (Opus) / $13 (Sonnet) |
| Images | $15 | ~$17 ⚠️ |
| Voice | $10 | $0 (Kokoro), or about $8 with ElevenLabs Flash plus the Starter plan |
| Hosting | $15 | $0 local, or about $10–15 for a future VPS (needs approval) |
| Contingency | $10 | ~$32 |
| **Total** | **$150** | **~$118** |

## 3. Cheaper and pricier knobs
- **Zero generated video** (stills plus motion graphics only): saves about $72/mo, so roughly $46/mo total.
- **Runway gen4.5** instead of gen4_turbo: $0.12/s, about $173/mo for video alone. **Exceeds the cap**, so the budget guard blocks it at the default settings.
- **ElevenLabs Flash** narration: about $0.03 per Short, or $1.80/mo plus a $6/mo plan for commercial rights.
- **Fewer, longer clips:** provider minimums apply (for example `aleph2` has a 56-credit minimum).

## 4. Fixed and one-time costs
| Item | Cost | Notes |
|---|---|---|
| Runway API credit top-up | reported $10 minimum ⚠️ | Needs your purchase approval |
| Anthropic API | pay-as-you-go | Set a Console spend limit too |
| Google Cloud / YouTube API | $0 | Quota based. The compliance audit is free but takes time |
| Domain + TLS (remote access only) | ~$10–15 per year | Deferred, optional |

## 5. Development costs
- Claude Code usage for building YouAgent is billed under your Claude plan, separately from the $150 operating budget. Sessions run M0–M8 over several sessions, and no fixed time or token figure is promised.
- Local development needs **no paid services**. Every milestone through M3, and every test, runs in mock mode at $0.
- Live verification in M4 and M6 uses a **small smoke-test budget (suggested $3)**, and only after you approve it.
- Disk: about 10–15 GB for Docker images, local models (Kokoro about 330 MB, whisper small about 500 MB) and media.

## 6. Runtime enforcement summary
- Monthly cap (default $150), daily cap (monthly ÷ days × 1.5), per-brief cap (the brief's `budget_limit`), and per-run cap (default $5).
- Prices include provider minimums and rounding. Any price that is unknown or unverified **blocks** the call until it is configured.
- Second, owner-side layer: Runway API credits are prepaid, which is a hard ceiling. Also set a monthly spend limit in the Anthropic Console.
- Cancelling a run lists any in-flight paid calls that cannot be refunded.
- Every paid call reserves its estimate first. Concurrent runs cannot jointly exceed a cap (row-locked accounts, tested with 50 parallel reservations).
- The dashboard shows estimate, reserved, actual and remaining. Mock costs are shown as "$0 (mock)" and never mixed into real totals.
