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
| Current Home Assistant Core | The #522 fix merged in [PR #530](https://github.com/troykelly/homeassistant-emby/pull/530) and [shipped with an HA 2026.10.4 test result](https://github.com/troykelly/homeassistant-emby/issues/522#issuecomment-7652503369). On 2026-12-14 the current stable Core was [2026.12.2](https://github.com/home-assistant/core/releases/tag/2026.12.2), but the [latest published test plugin](https://pypi.org/project/pytest-homeassistant-custom-component/0.13.375/) required Core 2026.10.4. | Open: no 2026.12.2 suite result. Do not label 2026.10.4 or the pinned CI lane as current stable. |
| Stable Emby acceptance matrix | The #524 read-only fixtures and #493 replay test are on main. On 2026-12-14, authenticated `GET /System/Info` returned 200 on stable 4.10.2.0. A read-only `GET /Sessions` returned 200 and showed an existing session with `NowPlayingItem`. | Open: a reported session is not an authorized target or evidence of an integration playback transition. No playback, queue, disconnect, or other control action ran. |
| Supported versions and known issues | The published v0.9.15 addendum and v0.9.18 notes identify tested versions and preview limits. | Complete as a disclosure, not a substitute for the open gates. |

### Stable Emby matrix handoff

Record the integration tag, Core and Emby versions, client family/version, and expected and observed results for each row. Report `pass`, `fail`, or `not run` for each case. Attach only sanitized fixtures or state changes; omit endpoint addresses, credentials, session/device/user IDs, and item names.

| Live case | What qualifies as evidence | Current coverage |
| --- | --- | --- |
| User-scoped browse | Browse the approved library from Home Assistant and verify the expected item types and profile visibility. | #524 checks replay sanitized read-only Emby API responses, not live Home Assistant browse. |
| Playback and state | Start approved test media from Home Assistant; check playing, pause, resume, seek, and stop against the target client and the Home Assistant entity. | #493 replays an observed paused snapshot and derived idle snapshot. It does not show a live pause/resume sequence or paused progress frame. |
| Album queue | Play or enqueue an approved test album and verify track order and advancement in the target client (#349). | No authorized live queue result. |
| Disconnect and recovery | Disconnect only the approved test client; verify the integration clears stale playback and detects the client on reconnect. | No authorized live disconnect result. Do not restart a shared server for this check. |

No authorized playback target appeared in #362 during this check. The issue must explicitly authorize the stable Emby playback target and the permitted operations before any control action. A valid API key, an existing session, or a sanitized fixture does not give that authorization.

### Release asset receipt (2026-12-14)

The published, non-draft [v0.9.18 release](https://github.com/troykelly/homeassistant-emby/releases/tag/v0.9.18) points to `45dd73d78bc39a971f527679a73981c0e82fec5e`; the [release workflow](https://github.com/troykelly/homeassistant-emby/actions/runs/49224920073) passed. The downloaded `embymedia.zip` is 221,595 bytes, passed ZIP integrity validation and contains the `embymedia` 0.9.18 manifest. Its SHA-256 is `73e840b29bf1b5baa3589f6d6959673c6bc5037b4aff1989fbb2ab130125b998`. Main at `9b778690f2bd9e819e940887ca6a9f618f96a96e` differs from that release only in troubleshooting documentation.

A published tag and its asset are the production point. They confirm publication, not live compatibility: keep #362 open until the current Core lane and authorized stable Emby playback matrix have results.
