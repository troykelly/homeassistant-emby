# Integration and upstream release review tracker (#362)

[Issue #362](https://github.com/troykelly/homeassistant-emby/issues/362) is the canonical review backlog. This document records its release decisions and acceptance evidence; it is not a certification of every Home Assistant release, Emby preview, or client. The reviewed window starts at [v0.6.0](https://github.com/troykelly/homeassistant-emby/releases/tag/v0.6.0) and ends on 2026-12-04 at `7784a8fa8a76419df53812c918c462956baee385`. The four commits after the tag and before that review point affect development, documentation, and report forms, not integration runtime.

## Integration audit: prioritize boundaries and recovery

The issue's [backlog table](https://github.com/troykelly/homeassistant-emby/issues/362) groups access boundaries, diagnostics, startup, discovery, disconnect recovery, UI settings, Emby contracts, sensors, automation, compatibility, browse, and metadata. The [high-priority disposition record](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7535104345) tracks #340, #341, #342, #351, #323, #326, and #332. Their fixes first appeared in v0.7.0–v0.8.4. The record distinguishes a merged fix from live verification: #351 has residual counters in #523, #326 has a mocked disconnect test but no live restart, and #332 lacks a live reproduction of the original HTTP 500. #325, #337, and #339 were superseded by #323. These facts do not establish the stable playback matrix.

## Post-v0.6.0 upstream review

| Upstream | Observed changes | Integration decision |
| --- | --- | --- |
| [Home Assistant Core releases](https://github.com/home-assistant/core/releases) through 2026.12.0 | 51 stable releases after the baseline (11 monthly and 40 patch releases) and 77 prerelease tags were inventoried in #362. March required Python 3.14.2 or later. | Track a minimum Core lane (#343), current-Core tests (#522), reload behavior (#361), device registry migration (#352), and August media-source search (#353). Do not equate a release inventory with runtime testing of each tag. |
| [Home Assistant developer notices](https://contributors.home-assistant.io/blog/) | May reload advice, August media-source search, September Probatio, and October config-entry return guidance. | Keep voluptuous imports and boolean entry results where supported. Do not add the June HTTP token migration: it was [reverted](https://github.com/home-assistant/core/pull/173466) in 2026.6.3. |
| [Emby Server stable changelog](https://emby.media/community/topic/146556-changelog-emby-server/) | 4.9.5.0, 4.10.0.40, 4.10.1.0, and 4.10.2.0 followed the 4.9.3.0 baseline. | Evaluate user-scoped dynamic sections and old-server fallback (#357), playlist browse and artwork, and album queue requests (#349). Do not assume bundled Web functions have equivalent server APIs. |
| [Emby preview releases](https://github.com/MediaBrowser/Emby.Releases/releases) | Vendor image inventories include 4.10.0.1–31 and 4.11.0.1, .3–13, .18–22; release notes explicitly cover 4.11.0.13, .19–22. | Treat 4.11.0.22 as beta-only; research markers (#358) and metadata (#334) only after field-level API checks. Image tags are not per-build changelogs or evidence of a supported API. |

The [v0.9.15 release](https://github.com/troykelly/homeassistant-emby/releases/tag/v0.9.15) contains the dated supported-version, known-issue, and preview-limit addendum for #362. Its published tag points to `99eae39c96ce8bc0758d6eba96c2dc109315dd6f`; its `embymedia.zip` asset exists. This is artifact evidence, not acceptance of every runtime scenario.

## Acceptance gate: Not complete

| Gate | Evidence on relevant main/release commit | State |
| --- | --- | --- |
| High-priority backlog disposition | [Issue comment](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7535104345) records the seven high-priority outcomes and residual risks. | Complete as triage, not live verification. |
| Minimum Home Assistant Core | HA 2025.11.3: 2,784 tests passed, 100% coverage on `99eae39c96ce8bc0758d6eba96c2dc109315dd6f` ([evidence](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7534761709)). | Passed on the named main commit. |
| Current Home Assistant Core | HA 2026.10.4 fails on that main commit. A 2,786-test, 100%-coverage pass exists only on the unmerged #522 branch ([evidence](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7541996491)). | Open: #522 must reach the relevant main/release commit and pass there. Do not apply branch-only results to main. |
| Stable Emby acceptance matrix | No authorized playback target. Sanitized read-only fixtures and contract tests remain #524; read-only checks cannot prove playback. | Open: #524 plus explicitly authorized playback targets and representative stable-server playback, queue, browse, and disconnect checks. Do not write to a live server without a target. |
| Supported versions and known issues | The published v0.9.15 release addendum identifies tested versions and limits, including preview-only claims. | Complete as a disclosure, not a substitute for the two open gates. |

No authorized playback target was supplied for the stable Emby matrix. Do not close #362 until the current-Core result applies to the relevant main/release code and the sanitized stable Emby matrix has authorized playback results. The production point remains a published GitHub release with its version tag and `embymedia.zip`, not a pushed branch or an unmerged result.
