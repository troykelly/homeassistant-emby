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

### Historical acceptance checkpoint (2026-12-14)

Not complete at that checkpoint: HA 2025.11.3 had passed 2,784 tests with 100% coverage on `99eae39c96ce8bc0758d6eba96c2dc109315dd6f` ([record](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7534761709)). HA 2026.10.4 had passed tests for #522 ([record](https://github.com/troykelly/homeassistant-emby/issues/522#issuecomment-7652503369)), but it was not the current stable release. No authorized playback target had been recorded for the matrix. Read-only probes confirmed stable Emby 4.10.2.0; they did not establish playback or reconnect behavior. The new evidence below supersedes that checkpoint for v0.10.0.

## v0.10.0 acceptance gate

| Gate | Evidence and scope | State |
| --- | --- | --- |
| High-priority backlog disposition | [Issue comment](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7535104345) records the seven high-priority outcomes and residual risks. | Complete as triage, not live verification. |
| Minimum Home Assistant Core | The supported floor is Core 2026.8.0 with Python 3.14.2 (#352). The [minimum Core record](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7823361832) reports 3,076 offline tests on the floor branch, including per-entry device migration. The separate live run used `08fe532`. The [historical 2025.11.3 result](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7534761709) does not apply to this release. | Passed offline on the floor branch and live at the named source commit. |
| Current Home Assistant Core | [Core 2026.12.2](https://github.com/home-assistant/core/releases/tag/2026.12.2) passed the full offline suite for v0.9.21 with the official `pytest-homeassistant` plugin. It [passed live Emby playback and reconnect](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7822943021) on `08fe532`. Core 2026.10.4 is a separate offline CI lane; the historical 2026.2.3 test pin is below the support floor. | Passed offline on the prior release candidate and live at the named source commit. |
| Stable Emby acceptance matrix | An isolated Emby Server 4.10.2.0 and Emby Web in Chromium served a generated three-track album on Core 2026.8.0 and 2026.12.2. Both tests used `08fe532`, which contains the #568 transport fix; neither tested the final release ZIP. Earlier read-only probes, #524 fixtures, and #493 replay tests are distinct from this live result. | Passed for the scoped client tests below. No server restart, preview, or other-client result. |
| Supported versions and known issues | The [v0.10.0 notes](../CHANGELOG.md#0100) identify the upgrade path, tested versions, unsupported Core versions and previews, and the artwork authorization limit. | Complete as disclosure, not publication or live acceptance of the packaged integration. |
| Release asset receipt | After the #572 devcontainer PR merges, verify the published v0.10.0 tag, ZIP integrity, and manifest version against the tag. | Pending publication; prior receipts do not verify v0.10.0. |

Run both supported Core offline lanes against the release candidate as described in the [contributor guide](../CONTRIBUTING.md#supported-home-assistant-core-acceptance). Keep source-commit live evidence separate from the offline and release asset results.

### Stable Emby matrix: live results and limits

The [current Core run](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7822943021) and [minimum Core run](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7823361832) addressed only the dedicated test entry and player. No existing user session was used. A valid API key, existing session, or sanitized fixture does not authorize playback or other control actions.

| Live case | Result on Core 2026.8.0 and 2026.12.2 |
| --- | --- |
| Album browse | Pass: Home Assistant WebSocket browse returned all three generated tracks. This verifies browse for the test library, not visibility across profiles. |
| Playback and state | Pass: `play_media`, `media_pause`, `media_play`, `media_seek` (12 seconds), `media_next_track`, `media_previous_track`, and `media_stop` returned HTTP 200. State, position and track changes confirmed the effects. v0.9.21 failed pause before the #568 fix. |
| Album transport | Pass for album playback and manual next/previous: first → second → first. Separate enqueue requests and automatic advancement were not tested. |
| Client disconnect and recovery | Pass: closing the tab on 2026.12.2 reported off/unavailable; reopening it restored the same entity to idle. On 2026.8.0, full browser-context shutdown reported unavailable and restoring the browser identity returned the same entity to idle. Tab closure alone was not reliable within 240 seconds on the minimum lane. Emby Server restart was not run. |

For #494, the [signed-proxy load test](https://github.com/troykelly/homeassistant-emby/issues/494#issuecomment-7822706112) on v0.9.21 returned 300 nonempty JPEG variants of one synthetic poster on each Core version tested (2026.2.3 and 2026.12.2), at concurrency 60. This is timing evidence only: neither the Home Assistant signature nor the shared server key maps a Home Assistant user to an Emby profile. It does not verify cross-profile authorization or isolation.

### Release asset receipt (2026-12-14)

The published, non-draft [v0.9.18 release](https://github.com/troykelly/homeassistant-emby/releases/tag/v0.9.18) points to `45dd73d78bc39a971f527679a73981c0e82fec5e`; the [release workflow](https://github.com/troykelly/homeassistant-emby/actions/runs/49224920073) passed. The downloaded `embymedia.zip` is 221,595 bytes, passed ZIP integrity validation and contains the `embymedia` 0.9.18 manifest. Its SHA-256 is `73e840b29bf1b5baa3589f6d6959673c6bc5037b4aff1989fbb2ab130125b998`. Main at `9b778690f2bd9e819e940887ca6a9f618f96a96e` differs from that release only in troubleshooting documentation.

A published tag and its asset confirm publication, not live compatibility. The receipt above only verifies v0.9.18. The v0.10.0 publication check belongs to #569; neither it nor the scoped playback result closes the other #362 backlog items.
