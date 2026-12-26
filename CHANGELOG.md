# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.19.0] - 2026-12-26

### Added
- Browse an Emby server from Home Assistant without a connected player. Target the **Emby Server** device with `embymedia.library_query` for paged libraries, folders, genres, artists, recent items, recommendations and progress, then use `embymedia.library_item` for details, signed artwork and available chapters ([#705](https://github.com/troykelly/homeassistant-emby/issues/705), [PR #706](https://github.com/troykelly/homeassistant-emby/pull/706)).
- Use `embymedia.play_audiobook` to start an audiobook part, resume its saved position or select a chapter. Choose the player explicitly. It must have one active, unshared, remote-controllable audio session on the same server and browsing profile. If the session is missing, ambiguous or has changed, the request fails without falling back to another player ([#704](https://github.com/troykelly/homeassistant-emby/issues/704), [PR #706](https://github.com/troykelly/homeassistant-emby/pull/706)).

### Changed
- API request logs and metrics now group requests by endpoint path without query strings. Requests that differ only in their query parameters share one entry in the metrics.

### Upgrade notes
- No configuration migration is required. These three new actions require a response and leave existing playback actions unchanged. They require an authenticated, active, non-system Home Assistant user and an enabled browsing profile. Home Assistant permissions and the server's artwork profile policy apply; a signed artwork URL does not grant library access. Playback also requires control of the selected player.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later. Automated tests passed on Core 2026.8.0 and 2026.10.4. Authenticated actions were tested in isolation on Home Assistant Core 2026.12.2.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested in isolation with synthetic media. Library queries and signed artwork worked without a player. A simulated session recorded start, resume and chapter requests at 0, 42 and 30 seconds respectively, and a stale session was rejected. These checks did not verify playback on a physical player.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Chapter availability depends on how Emby identifies the book and its library. The same files can expose chapters in a native audiobook library but none in a mixed library. Resume positions are per playable part. An accepted playback request does not guarantee that the player will honor the requested position.

## [0.18.1] - 2026-12-21

### Fixed
- Seek forward or backward beyond the buffered portion of eligible videos played in Home Assistant's native **Media → Web browser** player. The integration requests seekable H.264/AAC HLS instead of progressive MP4 for eligible conversions, including videos opened through ordinary Movies and TV Shows folders such as Decade and through the optional **Audio & subtitles** folder. Direct playback and other playback targets are unchanged; the chosen tracks are preserved ([#697](https://github.com/troykelly/homeassistant-emby/issues/697), [PR #700](https://github.com/troykelly/homeassistant-emby/pull/700)).

### Upgrade notes
- No configuration migration is required. Ordinary playback still starts with one selection. HLS requires a compatible Emby server, a configured browsing profile, a known source and playback session, and a positive duration up to 12 hours. With no bitrate limits configured, HLS requests **4 Mbps video** and **128 kbps audio**. A configured video bitrate limit is treated as a combined budget: the requested AAC bitrate (the configured audio rate or 128 kbps) is subtracted to calculate the H.264 request.

### Supported versions
- Home Assistant Core **2026.8.0** remains the minimum with Python **3.14.2** or later; Core **2026.12.2** is the stable acceptance lane. Signed streams were tested on both Core versions with decoded audio and subtitle choices. The native Chromium dialog on Core 2026.12.2 verified forward and backward seeks beyond the buffered range with decoded frames at the requested positions.
- Emby Server **4.9.1.90** remains the documented minimum; its HLS endpoint and segment decoding were tested in isolation, not in the native dialog. Emby Server **4.10.2.0** was tested with synthetic media in the native dialog and through signed streams. These source checks do not verify playback on a physical remote player or installation of the exact published ZIP through Marketplace.
- Emby Server **4.11 previews** were not tested; they remain beta-only and unsupported.

### Known issues
- HLS seeking can pause while Emby transcodes the requested part. Older or unknown server versions, missing negotiation details, and other configured containers for ordinary playback retain the existing stream route. A converted progressive MP4 can display its full duration without supporting arbitrary seeking; Home Assistant does not simulate byte-range support.
- The ordinary playback dialog still does not offer audio or subtitle switching during playback ([#698](https://github.com/troykelly/homeassistant-emby/issues/698)). Use **Audio & subtitles** to choose audio, supported embedded SRT/SubRip subtitles, or **Play without subtitles** before playback. The stock Media Grid keyboard limitation remains; switch to **List** for visible focus and keyboard navigation ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.18.0] - 2026-12-20

### Added
- Choose audio and subtitles before playing a movie or episode in Home Assistant's Web browser player ([#684](https://github.com/troykelly/homeassistant-emby/issues/684), [PR #694](https://github.com/troykelly/homeassistant-emby/pull/694)):
  1. Open **Media → [your Emby server] → Audio & subtitles**.
  2. Open a video library, choose a movie or episode, then choose a version if offered.
  3. Choose an audio track, then select **Play without subtitles** or **Play with … subtitles**. **Play without subtitles** overrides the server's default subtitle selection.
- This path requires Emby to convert the video to MP4 with H.264 video and AAC audio. Only supported embedded SRT/SubRip subtitles are offered, and selected subtitles are burned into the video. To change tracks, return to the Media browser and choose again. This does not send track commands to remote Emby players.

### Upgrade notes
- No configuration migration is required. Ordinary Movies and TV Shows selections still start playback without extra steps, using the existing playback settings and server defaults.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. The full runtime suite was tested on each Core version: 4,037 passed, one skipped, with 100% coverage. Native Media Grid and List were checked on desktop and at mobile widths of 390 and 320 pixels, including German track labels.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested in isolation with a synthetic movie: all six combinations of two audio tracks and three subtitle choices (Off, English and German) played in Chromium. Audio decoded from Home Assistant's signed streams confirmed 440 Hz and 880 Hz selection; decoded video pixels distinguished the three subtitle choices. These source checks do not establish physical player playback or verification of the exact published ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Stock Home Assistant Media Grid can hide keyboard focus or fail to open folders from the keyboard. Use **Media → overflow menu → List**; tab to the list, use the arrow keys to move between choices, and press Enter to open or play the selected row. List also makes longer track labels easier to read ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).
- Track selection is only available before playback. The server must allow conversion, which can use more resources than direct playback. External subtitles and embedded formats other than SRT/SubRip are not offered in this path.

## [0.17.3] - 2026-12-20

### Fixed
- Show the full movie duration from startup in Home Assistant's Web browser player when Emby returns a fragmented MP4 transcode with missing track durations. The proxy uses the selected source's runtime to fill zero durations in the MP4 initialization segment. Direct playback and partial responses are unchanged ([#685](https://github.com/troykelly/homeassistant-emby/issues/685), [PR #689](https://github.com/troykelly/homeassistant-emby/pull/689)).
- Advertise only verified mute capabilities and report queue position only when the current item's ID identifies a single queue entry. The control documentation now distinguishes supported actions from unsupported remote parameters and queue actions ([#686](https://github.com/troykelly/homeassistant-emby/issues/686), [PR #691](https://github.com/troykelly/homeassistant-emby/pull/691)).

### Upgrade notes
- No configuration migration is required. Home Assistant exposes mute and unmute as one feature, so `media_player.volume_mute` is no longer supported on clients that report `Mute` without `Unmute`. Update automations and dashboards that assumed a mute-only client could use this action.
- `queue_position` is absent when the current item is unknown, missing from the queue or appears more than once. Templates and automations should handle an absent attribute rather than assuming position 1. When available, `queue_position` remains one-based; `queue_size` is unchanged.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. Chromium on both Core versions and the native Media playback dialog on Core 2026.12.2 were tested with the duration fix.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this patch.
- Emby Server 4.10.2.0 was tested with a synthetic eight-second clip. With the second fragment withheld for four seconds, converted playback reported 8.083 s at startup instead of 6.083 s, and direct playback remained at 8.000 s. These source checks do not establish physical player playback or validation of the exact published ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Correct duration does not add random seeking to converted streams that do not support byte ranges. Existing profile, artwork, series-resume and native frontend limitations are unchanged.

## [0.17.2] - 2026-12-20

### Fixed
- Restore missing Play, Pause, Stop, Next and Previous controls for Emby Windows and other remote-controllable clients that report both Audio and Video as playable media types and all four general commands `SetVolume`, `ToggleMute`, `SetRepeatMode` and `SetShuffle`. Inference is used only when no explicit Playstate command is listed (including seek, rewind, fast-forward and play/pause commands); explicit partial command lists take precedence. Remote-disabled and navigation-only clients do not gain transport controls through this inference, and the existing narrow AndroidTv exception and empty-command-list behavior are unchanged. No configuration migration is required ([#683](https://github.com/troykelly/homeassistant-emby/issues/683), [PR #687](https://github.com/troykelly/homeassistant-emby/pull/687)).

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. Both Core versions were tested with the merged runtime fix: 3,908 tests passed, one skipped, with 100% coverage on each. Native Home Assistant More Info testing with a synthetic Emby Windows 2.330.2.0 session verified Pause while playing, Play while paused, and Previous, Next and Stop in both states, including routing each action to the corresponding Playstate command. This does not establish physical player playback or validation of the exact published ZIP or Marketplace upgrade.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this patch.
- Emby Server 4.10.2.0 was not tested with a live physical client for this patch; transport verification used a synthetic session rather than commands to real players.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Clients with nonempty general-command lists that do not meet the playback signature or existing AndroidTv exception may still omit transport controls if they do not report explicit Playstate commands. The existing v0.17.1 browser playback, profile, artwork, series-resume and native frontend limitations remain unchanged.

## [0.17.1] - 2026-12-19

### Fixed
- Fix blank video and a stuck 0:00 playback dialog when selecting a movie for the Web browser in Home Assistant Media, including **Movies → Genre → Science Fiction**. Converted MP4 streams explicitly request H.264 video and AAC audio rather than relying on Emby's default codecs. Direct MP4 playback, WebM, media-source routing and bitrate settings are unchanged ([#679](https://github.com/troykelly/homeassistant-emby/issues/679), [PR #680](https://github.com/troykelly/homeassistant-emby/pull/680)). No configuration migration is required for this patch.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. Both Core versions were tested with signed streams in a Chromium video element from Genre and All Movies, with decoding and advancing playback verified. The stable lane decoded all 192 frames through the end. Native Media Web browser dialog playback was also verified on Core 2026.12.2.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this patch.
- Emby Server 4.10.2.0 was tested with a synthetic HEVC/AC3 MKV that returned HTTP 500 in v0.17.0. With the fix the converted MP4 decoded at 480 × 270 with advancing playback time in the native Home Assistant dialog; a direct MP4 remained playable. These source checks do not establish physical player playback or verification of the exact published ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- The existing v0.17.0 profile, artwork and series-resume limitations remain unchanged. Stock Home Assistant Media Grid focus and folder activation remain limited; use **Media → overflow menu → List** for visible keyboard focus, and Tab to recover focus after Reconfigure validation. Native Media alert contrast remains an upstream frontend issue ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.17.0] - 2026-12-19

### Added
- Home Assistant administrators can manage per-server artwork access using **Settings → Devices & services → Emby Media → Configure → Artwork access**. Choose named Home Assistant users and Emby profiles, review changes that may widen access, disable enforcement without discarding mappings, and re-enable with fresh account validation. The screen also displays the server ID, without needing diagnostics ([#587](https://github.com/troykelly/homeassistant-emby/issues/587), [PR #675](https://github.com/troykelly/homeassistant-emby/pull/675)).
- Reconfigure offers a confirmed connection-only repair when authentication and the original server identity are verified but profile lookup encounters a timeout or HTTP 503. Choose Retry profile lookup, Cancel, or review and explicitly confirm the connection change. Identity and connection are revalidated before saving; browsing profile, discovery and artwork settings are preserved. Authentication failures, malformed responses and a valid empty directory are not treated as transient outages ([#623](https://github.com/troykelly/homeassistant-emby/issues/623), [PR #676](https://github.com/troykelly/homeassistant-emby/pull/676)).

### Fixed
- Both native Media browsers filter the `#` partition for artists and albums according to Emby's sort order before paging, and constrain music playlists to the selected music library and browsing profile ([#630](https://github.com/troykelly/homeassistant-emby/issues/630), [PR #673](https://github.com/troykelly/homeassistant-emby/pull/673)).
- Clarify the difference between selected-profile and all-user discovery sensors, and show interval units, ranges and defaults consistently across supported locales. No polling or discovery behavior changes ([#589](https://github.com/troykelly/homeassistant-emby/issues/589), [PR #672](https://github.com/troykelly/homeassistant-emby/pull/672)).

### Documentation
- Refresh installation, configuration, automation and troubleshooting guidance for browsing profiles, artwork visibility, entity naming, polling, voice limitations, explicit series resume, diagnostic privacy and safe connection recovery ([#604](https://github.com/troykelly/homeassistant-emby/issues/604), [PR #674](https://github.com/troykelly/homeassistant-emby/pull/674)).

### Upgrade notes
- **Options clients:** Configure now starts with a menu instead of the old initial settings form. External clients that drive the Home Assistant options flow must select `general` (General settings) from the initial menu before submitting the previous settings fields. Saving artwork changes reloads that integration entry automatically; no Home Assistant restart is required for native saves.
- **Artwork compatibility:** Both independent allowances, **Allow unmapped users** and **Allow shared signed URLs**, default to `true`. Existing installations retain their compatibility behavior unless policy is configured. To require verified mappings, turn both off and add mappings for the intended users; disabling shared signed URLs may break artwork in some clients. These policies govern artwork only, not other metadata, media browsing, or streaming.
- **YAML migration:** Existing explicit YAML policy remains authoritative and is shown read-only in Options; it is never copied to native settings. Removing the server's YAML policy and restarting Home Assistant restores any previously saved native policy, including its enabled state and allowances; if none exists, normal HA-authenticated compatibility behavior resumes. Review retained settings before removing YAML. Disabling a native policy retains its mappings and allowances; re-enabling with saved mappings requires a working account directory to verify them. Lookup failure does not delete existing restrictions.
- All-user discovery does not enable media browsing. A named enabled browsing profile remains necessary for encoded selections, container expansion, universal audio and explicit series resume. Validated literal raw item IDs for ordinary play remain supported without a browsing profile. After connection-only repair, profile-dependent features may still be unavailable until lookup recovers.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. Both Core versions were tested on merged runtime `3e5b3e1` for headless browse and targetless range requests. Native artwork/poster QA was performed on candidate `7f23d05`.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server: merged-runtime headless browse traversed 366 nodes and 219 playable items without errors on each Core version. Four targetless signed stream requests returned HTTP 206 on each without active players. Player-free scoped search and playlist scope were verified on disposable Emby; positive numeric music fixtures were covered offline only. These checks do not establish physical device playback or verification of the exact published ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Mapped artwork can be absent if scoped visibility cannot be established within the bounded search (500 results, 1 MiB or five seconds). Artwork policies do not provide privacy for other entity metadata. Connection-only repair preserves settings but cannot restore unavailable browsing profiles.
- Continue Watching does not automatically seek when selected from Media. Use the explicit `resume_series:<id>` automation action with a specific player and eligible scoped progress for series resume.
- Stock Home Assistant Media Grid mode has invisible keyboard focus on playback controls and unreliable folder activation. Open **Media → overflow menu → List** instead, then Tab to a named row and Enter to open it. After a failed Reconfigure validation, use Tab to return focus to the form. Stock Media error alerts have insufficient contrast in both default themes, so switching themes alone is not a fix. These are native frontend limitations reproduced without Emby, not integration artwork or folder labels ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.16.0] - 2026-12-19

### Added
- Explicit series resume through `media_player.play_media` with `media_content_id: "resume_series:<id>"`, `media_content_type: episode` and the native series ID on the target player's server. It uses the configured profile's Emby Next Up episode at its saved position, or a unique unfinished episode if Next Up is empty. It rejects missing, ambiguous or invalid progress rather than starting an arbitrary episode. Ordinary play is unchanged ([#616](https://github.com/troykelly/homeassistant-emby/issues/616), [PR #669](https://github.com/troykelly/homeassistant-emby/pull/669)).
- Privacy-conscious diagnostics include aggregate server and client health, request timings, cache and connection data without exposing identities, request routes or media. They distinguish offline, unknown and missing runtime state without additional server requests ([#586](https://github.com/troykelly/homeassistant-emby/issues/586), [PR #663](https://github.com/troykelly/homeassistant-emby/pull/663)).

### Fixed
- Discard late REST session snapshots superseded by newer WebSocket pushes, disconnection or shutdown. Subsequent fresh REST polling remains available for recovery ([#601](https://github.com/troykelly/homeassistant-emby/issues/601), [PR #661](https://github.com/troykelly/homeassistant-emby/pull/661)).
- Re-arm the actual pending Home Assistant session and library timers when WebSocket health changes, without duplicate callbacks or scheduling after unload ([#591](https://github.com/troykelly/homeassistant-emby/issues/591), [PR #665](https://github.com/troykelly/homeassistant-emby/pull/665)).
- The server connectivity entity is unavailable before its first check, off after a failed server check and on after successful recovery, even if the data is unchanged. Optional endpoint failures do not mark the server offline ([#590](https://github.com/troykelly/homeassistant-emby/issues/590), [PR #664](https://github.com/troykelly/homeassistant-emby/pull/664)).
- Discovery refreshes share an eight-request concurrency limit per entry across setup, recurring polls and manual refreshes. Successful sections retain separate cache expiry; failed or stale sections can refresh independently. Cached data cannot hide a complete transport outage ([#593](https://github.com/troykelly/homeassistant-emby/issues/593), [PR #662](https://github.com/troykelly/homeassistant-emby/pull/662)).
- Overlap independent startup refreshes after server identity validation, with at most eight concurrent requests, and remove unused virtual-folder reads. Optional failures remain isolated ([#595](https://github.com/troykelly/homeassistant-emby/issues/595), [PR #668](https://github.com/troykelly/homeassistant-emby/pull/668)).
- Distinguish folders from videos in native Media, and localize integration-generated browse headings while preserving Emby library and item names, existing routes, artwork and playback metadata ([#627](https://github.com/troykelly/homeassistant-emby/issues/627), [PR #666](https://github.com/troykelly/homeassistant-emby/pull/666)).
- Universal audio resolution now requires a verified, enabled browsing profile before signing a stream URL. Missing or unavailable profiles produce actionable Reconfigure guidance rather than an invalid unscoped audio request. Bitrate settings remain in effect; the integration does not borrow a session profile or fall back to static audio ([#612](https://github.com/troykelly/homeassistant-emby/issues/612), [PR #667](https://github.com/troykelly/homeassistant-emby/pull/667)).

### Upgrade notes
- **Diagnostics migration:** `server_info.server_id` is no longer available in Home Assistant diagnostics. Existing YAML artwork access mappings do not need to change. For new mappings, an administrator can obtain the server's `Id` privately from the authenticated Emby `GET /System/Info` endpoint. Keep the API key in the authentication header, not in the URL. Do not share the response, key or server ID. Rename downloaded diagnostics before sharing if the filename identifies the device.
- Select an enabled, named browsing profile using **Settings → Devices & services → Emby Media**, the server entry's menu, and **Reconfigure**. This is required for universal audio, browsing, encoded selections, container expansion and explicit series resume. Validated literal raw item IDs for ordinary play remain supported on API-key-only entries.
- Series resume is an explicit action for a specific Emby player. Omit `enqueue` or use `play` or `replace`; `add` and `next` are not supported. The action resolves one episode only and never enqueues the remaining series. The Continue Watching folder still lists items without automatically seeking when selected.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. Both were tested for headless browse and targetless signed stream regression on the merged release runtime (`a0b76b4`). The merged changes also passed their individual offline test gates.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server and a named profile. On both Core versions the merged runtime's headless browse traversal had 366 nodes, 219 playable items and no errors, with no active Emby players. Signed range requests returned HTTP 206 without a target for movies, home videos, episodes and tracks. Explicit resume selection was checked with real Emby progress and intercepted player dispatch, not actual device playback. These are source checks, not tests of the published release ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Explicit series resume is not automatic seeking for items selected in Media. It requires usable scoped progress, an enabled profile and a specific controllable player. New or fully watched series without an eligible Next Up item must be played through an ordinary selection.
- Artist and album number buckets and entity music playlist scope remain limited ([#630](https://github.com/troykelly/homeassistant-emby/issues/630)). Mapped artwork can still be absent if scoped visibility cannot be verified within its bounded search; artwork policies do not restrict other entity metadata, browse or streams.
- For visible keyboard focus on playback controls, choose **List** from the **Media** overflow menu. Native Media alert contrast and Reconfigure keyboard focus findings remain open ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.15.0] - 2026-12-19

### Fixed
- Automatically reconnect and resubscribe to Emby Sessions updates after a WebSocket interruption. REST session polling continues until the socket delivers consecutive valid, fresh Sessions snapshots and resumes if they stop. A handshake or unrelated message does not suppress polling ([#592](https://github.com/troykelly/homeassistant-emby/issues/592), [PR #651](https://github.com/troykelly/homeassistant-emby/pull/651)).
- Prevent in-flight discovery reads from restoring an invalidated cache. Retry once after an invalidation. If another invalidation arrives during that retry, the integration can display the last result temporarily but does not cache it; the next poll fetches a fresh result ([#594](https://github.com/troykelly/homeassistant-emby/issues/594), [PR #652](https://github.com/troykelly/homeassistant-emby/pull/652)).
- Validate same-server Emby Media Source selections before sending player commands. Preserve queue order for valid selections and reject malformed, foreign-server or empty selections and unavailable profiles without dispatching a command ([#598](https://github.com/troykelly/homeassistant-emby/issues/598), [PR #654](https://github.com/troykelly/homeassistant-emby/pull/654)).
- Signed video streams now request the media source selected during playback negotiation. Direct playback retains the selected source's container; transcoding still uses the configured output container. HTTP range requests still work ([#599](https://github.com/troykelly/homeassistant-emby/issues/599), [PR #655](https://github.com/troykelly/homeassistant-emby/pull/655)).
- Limit transcode cleanup on unload to four simultaneous stop requests and one five-second budget for that entry. Cancel unfinished requests without disturbing other entries ([#602](https://github.com/troykelly/homeassistant-emby/issues/602), [PR #656](https://github.com/troykelly/homeassistant-emby/pull/656)).
- Report the selected source audio stream's codec and channel layout, including changes within the same item. If no matching audio stream is reported, use the first audio stream as a fallback. These attributes describe the source, not the transcode output ([#603](https://github.com/troykelly/homeassistant-emby/issues/603), [PR #657](https://github.com/troykelly/homeassistant-emby/pull/657)).

### Upgrade notes
- **API-key-only entries:** Automations that pass a literal, validated raw Emby item ID to `media_player.play_media` remain supported. Encoded Emby Media Source selectors and container expansion now require an enabled browsing profile on the same entry. If an automation uses either, go to **Settings → Devices & services → Emby Media**, open the entry's menu, choose **Reconfigure**, and select an enabled, named Emby profile. The integration does not borrow a profile from an active session.

### Release workflow
- Use verified Node 24 builds of Checkout and GH Release, with checkout credential persistence disabled. The release trigger, permissions and `embymedia.zip` upload path are unchanged ([#653](https://github.com/troykelly/homeassistant-emby/issues/653), [PR #658](https://github.com/troykelly/homeassistant-emby/pull/658)).

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later. Core 2026.12.2 is the stable acceptance lane. Both Core versions were tested for headless browse and signed video stream regression after PR #655.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server on both Core versions: headless browse traversed 365 nodes with 219 playable selections and no errors. Targetless signed range requests returned HTTP 206 and 1,024 bytes for a home video, movie, episode and track. A separate disposable-server check verified the source stream selection fields. These tests do not verify physical device playback or installation of the published release.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Continue Watching lists resumable items but does not seek automatically ([#616](https://github.com/troykelly/homeassistant-emby/issues/616)). Artist and album number buckets and entity music playlist scope remain limited ([#630](https://github.com/troykelly/homeassistant-emby/issues/630)). Unscoped universal audio can still fail ([#612](https://github.com/troykelly/homeassistant-emby/issues/612)).
- For visible keyboard focus on playback controls, choose **List** from the **Media** overflow menu. Native Media alert contrast and Reconfigure keyboard focus findings remain open ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).
- The local workflow check verified the ZIP layout and manifest rewrite. The next published run must still confirm that the forced-runtime warning is gone and verify asset upload and the native Marketplace upgrade.

## [0.14.0] - 2026-12-19

### Added
- **All Movies** and **All Series** offer flat alphabetical views in the corresponding libraries in both native Media and Emby media-player browse. They retain the existing categories and playable item IDs, use the verified browsing profile and library scope, and page results 100 at a time. Series still expand into seasons. The global Media browser works without an active Emby player ([#615](https://github.com/troykelly/homeassistant-emby/issues/615), [PR #645](https://github.com/troykelly/homeassistant-emby/pull/645)).

### Fixed
- Artwork visibility checks for mapped Home Assistant viewers can now find the exact Emby item ID and type beyond the first 50 search results. The scoped membership search is bounded to 500 results (ten pages), 1 MiB and five seconds. Profile checks remain independent, with no change to shared-URL or unmapped-viewer defaults ([#584](https://github.com/troykelly/homeassistant-emby/issues/584), [PR #646](https://github.com/troykelly/homeassistant-emby/pull/646)).
- Artwork proxy authorization shares overlapping item metadata lookups and limits their concurrency. Each mapped-viewer decision still checks the enabled profile and scoped membership afresh. No authorization decisions are retained, and queue time counts against the decision deadline ([#583](https://github.com/troykelly/homeassistant-emby/issues/583), [PR #649](https://github.com/troykelly/homeassistant-emby/pull/649)).
- Proxy requests now have bounded connection-pool waits without imposing a total duration limit on progressing media streams. Timeouts before response headers return HTTP 504; other upstream failures return HTTP 502. When an upstream stream fails after the response starts, the proxy aborts it instead of reporting a successful end or trying to send a second response. Range requests remain supported ([#582](https://github.com/troykelly/homeassistant-emby/issues/582), [PR #647](https://github.com/troykelly/homeassistant-emby/pull/647)).

### Upgrade notes
- Choose **All Movies** or **All Series** inside the appropriate library to browse without the letter categories. Use **Next** and **Previous** for more results. Existing library categories and bookmarks still work. The native Media filter applies to the page on screen.
- The new views still require a named Emby profile on the server entry. Go to **Settings → Devices & services → Emby Media**, open the entry's menu and select **Reconfigure** to choose it. The artwork access policy remains separate; its mapped-viewer rules apply only to images from the artwork proxy, not to titles, browsing or playback.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. The combined features were tested offline on both Core versions: 3,579 passed, 1 skipped and 100% integration coverage per lane.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server and a named profile on both Core versions after the proxy repair (PR #647). Headless browse traversed 365 nodes with 219 playable items and zero errors on each Core version. Signed range requests without a target returned HTTP 206 for all four media classes (home video, movie, episode and track).
- Artwork authorization was also tested on real Emby Server 4.10.2.0: the upstream request count for 50 concurrent visibility checks fell from 150 to 101. Shared item metadata requests fell from 50 to 1, while 50 fresh profile checks and 50 scoped membership searches remained. This measures request reduction, not a latency improvement. These source tests do not verify the published ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Mapped artwork can still be absent for a permitted item when the membership search cannot prove exact visibility within its bounds, or when Emby fails to respond. There is no unrestricted fallback for mapped viewers. Artwork checks do not restrict other media or metadata access.
- Continue Watching does not implement automatic resume seeking ([#616](https://github.com/troykelly/homeassistant-emby/issues/616)). Artist and album number buckets and entity music playlist scope remain limited ([#630](https://github.com/troykelly/homeassistant-emby/issues/630)). Unscoped universal audio can still fail ([#612](https://github.com/troykelly/homeassistant-emby/issues/612)).
- For visible keyboard focus on playback controls, choose **List** from the **Media** overflow menu. Native Media alert contrast and Reconfigure keyboard focus findings remain open ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.13.0] - 2026-12-19

### Added
- **Continue Watching** and **Favorites** appear after the libraries in both Home Assistant **Media → Emby** and Emby media-player browse. Both folders use the selected Emby profile. The global Media browser does not need an active Emby player. Continue Watching lists resumable items; it does not automatically seek to the saved position ([#614](https://github.com/troykelly/homeassistant-emby/issues/614), [PR #639](https://github.com/troykelly/homeassistant-emby/pull/639)).
- The [Emby Media User Guide](https://github.com/troykelly/homeassistant-emby/blob/e7d7d69/docs/USER_GUIDE.md) explains artwork permissions for one admin, separate household logins and a shared display. It distinguishes per-viewer artwork checks from discovery metadata, browsing and playback ([#633](https://github.com/troykelly/homeassistant-emby/issues/633), [PR #637](https://github.com/troykelly/homeassistant-emby/pull/637)).

### Fixed
- Emby API requests now report the installed integration version in the `User-Agent` header (`HomeAssistant/Emby/0.13.0` for this release) instead of the old hard-coded version ([#622](https://github.com/troykelly/homeassistant-emby/issues/622), [PR #638](https://github.com/troykelly/homeassistant-emby/pull/638)).
- Overlapping profile checks share only the in-flight Emby request. Later requests verify the profile again; no permissions are cached. In each browse path, a test of 20 simultaneous root listings reduced upstream requests from 40 to 21. Blank or contradictory media-player searches no longer contact Emby ([#600](https://github.com/troykelly/homeassistant-emby/issues/600), [PR #636](https://github.com/troykelly/homeassistant-emby/pull/636)).
- Restore transport controls for remote-enabled Android TV sessions, such as NVIDIA Shield, that report the expected general commands but omit explicit playstate commands. Explicit capabilities still take precedence. The fallback does not add Seek ([#625](https://github.com/troykelly/homeassistant-emby/issues/625), [PR #641](https://github.com/troykelly/homeassistant-emby/pull/641)).

### Tests
- Update the combined-suite fixtures to expect shared profile verification while preserving profile-change and rejection checks in both browse paths ([#642](https://github.com/troykelly/homeassistant-emby/issues/642), [PR #643](https://github.com/troykelly/homeassistant-emby/pull/643)).

### Upgrade notes
- Browsing still requires a named profile. Go to **Settings → Devices & services → Emby Media**, open the server entry's menu and select **Reconfigure**. The integration does not use the profile of an active session as a fallback.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later. Core 2026.12.2 is the stable acceptance lane. The combined source was tested offline on both Core versions: 3,509 passed, 1 skipped and 100% integration coverage per lane.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server and a named profile on both Core versions. With no Emby players, the browse traversal had 363 nodes, 219 playable items and no errors on each Core version. Signed range requests without a playback target returned HTTP 206 and 1,024 bytes each for a home video, movie, episode and track. These checks did not install the release ZIP or verify the Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Continue Watching does not implement automatic resume seeking. Explicit series resume based on profile progress remains separate work ([#616](https://github.com/troykelly/homeassistant-emby/issues/616)).
- The Android TV transport controls were tested in native Home Assistant with synthetic Shield sessions and intercepted command dispatch only. No physical Shield was tested.
- Artist and album `#` results can still miss matches on later pages, and entity music playlist queries may omit the library scope ([#630](https://github.com/troykelly/homeassistant-emby/issues/630)). Unscoped universal audio can still fail without a named profile ([#612](https://github.com/troykelly/homeassistant-emby/issues/612)).
- For visible keyboard focus on playback controls, choose **List** from the **Media** overflow menu. Native Media alert contrast and Reconfigure keyboard focus findings remain open ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.12.1] - 2026-12-19

### Fixed
- Generic Emby `Video` items (including home videos) are now selectable for playback in both native Home Assistant Media and Emby media-player browsing. Unknown item types do not become playable ([#621](https://github.com/troykelly/homeassistant-emby/issues/621), [PR #626](https://github.com/troykelly/homeassistant-emby/pull/626)).
- Both Media browse routes now offer additional pages instead of silently stopping at the first 100 items. Movie and series `#` sections use the number and punctuation partition rather than including alphabetical titles. Requests retain the selected Emby profile and category filters ([#597](https://github.com/troykelly/homeassistant-emby/issues/597), [PR #629](https://github.com/troykelly/homeassistant-emby/pull/629)).

### Upgrade notes
- Use **Next** and **Previous** to navigate large libraries. Existing page-one bookmarks remain valid. The Previous link can return to the same first page with an explicit `/page/0` suffix. Native Back follows your visit history. The native Media filter applies only to the page on screen, not to the complete library.
- For visible keyboard focus on playback controls, open the overflow menu in **Media** and choose **List** instead of **Grid**. The stock Home Assistant Core 2026.12.2 frontend did not show visible keyboard focus on the Grid **Play media** control for movie and home-video items.
- A named Emby browsing profile is still required, even without any active players. To select it, go to **Settings → Devices & services → Emby Media**, open the server entry's menu and choose **Reconfigure**. Selecting **No browsing profile** still leaves library browsing off.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum with Python 3.14.2 or later; Core 2026.12.2 is the stable acceptance lane. The pagination repair was tested offline on both Core versions: 3,419 passed, 1 skipped and 100% integration coverage per lane (PR #629). The combined browse repairs were also tested with real Emby on both Core versions.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server, named profile and zero player entities. On each Core acceptance lane, the combined repairs traversed 361 nodes and exposed 219 playable items (205 home-video clips, 8 movies, 3 episodes and 3 tracks). Representative signed range requests returned HTTP 206 and 1,024 bytes for all four media classes without a playback target. Core 2026.12.2 native Media in Chromium also decoded a home-video clip at 320 × 180. No player commands were sent. These are source tests, not tests of the published v0.12.1 ZIP or Marketplace upgrade.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Artist and album `#` buckets still filter names after the server selects a page, so a page can contain few or no matches even if later pages contain qualifying items. Entity music playlist queries may also omit the library scope ([#630](https://github.com/troykelly/homeassistant-emby/issues/630)).
- Unscoped universal audio can still return HTTP 500 from Emby even with a valid signed Home Assistant request. Select a named Emby profile ([#612](https://github.com/troykelly/homeassistant-emby/issues/612)).
- The native frontend's Grid playback focus limitation has the List workaround above. Earlier Media alert contrast and Reconfigure keyboard focus findings also remain open ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.12.0] - 2026-12-18

### Added
- Recover an existing Emby connection and select a named browsing profile with Home Assistant's native Reconfigure flow. The flow verifies that the endpoint belongs to the same Emby server and preserves the existing entry and unrelated options ([#588](https://github.com/troykelly/homeassistant-emby/issues/588), [PR #618](https://github.com/troykelly/homeassistant-emby/pull/618)).

### Fixed
- Saving integration options preserves the legacy browsing profile and options outside the form. Explicit clearing of bitrate and device fields still works ([#585](https://github.com/troykelly/homeassistant-emby/issues/585), [PR #609](https://github.com/troykelly/homeassistant-emby/pull/609)).
- Register the signed stream proxy with Home Assistant so media-source audio and video can resolve independently of an Emby player. Signed range requests no longer fail because the proxy route is missing ([#610](https://github.com/troykelly/homeassistant-emby/issues/610), [PR #613](https://github.com/troykelly/homeassistant-emby/pull/613)).
- Native Media browse now reports an actionable `BrowseError` (not `Unresolvable`) when a server or browsing profile is unavailable, disabled or cannot be verified, or when no profile is selected. The integration never borrows the user of an active client. A successfully retrieved, genuinely empty folder still appears empty ([#596](https://github.com/troykelly/homeassistant-emby/issues/596), [PR #619](https://github.com/troykelly/homeassistant-emby/pull/619)).

### Upgrade notes
- To restore browsing, go to **Settings → Devices & services → Emby Media**, open the server entry's three-dot menu and select **Reconfigure**. Confirm the connection and select a named Emby browsing profile. No active Emby player or session is necessary. Select **No browsing profile** only if you want library browsing off.
- Use the final Emby API URL directly: enter the hostname or IP in **Host**, and set its port and **Use HTTPS** to match the final endpoint. If HTTP redirects to HTTPS, configure HTTPS directly. Emby API, artwork and stream requests do not follow redirects; configure reverse proxies to serve those paths without redirects. Re-enter the API key when the host, port or HTTPS setting changes, or when turning off HTTPS certificate verification. A different Emby server requires a separate entry.
- Home Assistant Media browsing uses the selected Emby profile. Discovery sensors, when enabled, use that profile or cover all Emby users if no profile is selected. These are different from the per-Home Assistant-user artwork access policy (`embymedia.artwork_access`), which applies only to the artwork proxy and does not restrict streams, browsing or exposed entity metadata. A browsing profile is not a substitute for that policy.
- Renderer clients must send the Home Assistant-signed stream URL without an extra `Authorization` header or Emby authentication header. Home Assistant validates the signed URL and supplies the Emby API key to the upstream server; clients do not need either credential.

### Supported versions
- Home Assistant Core 2026.8.0 remains the minimum, with Python 3.14.2 or later. Each of the four merged changes was tested offline on minimum Core. The stream and browse repairs were also tested on Core 2026.12.2, the stable acceptance lane. These are repair-level results, not tests of the published v0.12.0 artifact.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested with a disposable server and named profile on both Core acceptance lanes. Signed audio and movie range requests returned HTTP 206 with 1,024 bytes (PR #613), and headless Media browse traversed 152 nodes with 14 playable leaves (PR #619). These source tests did not exercise a playback target or install the release ZIP.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Unscoped universal audio can still fail: Emby Server 4.10.2.0 returned HTTP 500 when no `UserId` was present even though Home Assistant accepted the signed request. Select a named profile ([#612](https://github.com/troykelly/homeassistant-emby/issues/612)).
- Generic Emby `Video` (home video) leaves can still appear without the ability to play or expand them in either Media browse route. The separate fix for generic video is not included ([#621](https://github.com/troykelly/homeassistant-emby/issues/621)).
- Movie and TV `#` filters can include alphabetical titles, and entity media-player browsing can stop at the first 100 results. Corrections to filtering and entity pagination are not included ([#597](https://github.com/troykelly/homeassistant-emby/issues/597)).
- Native Home Assistant Media failure alerts have insufficient contrast in the tested Core 2026.12.2 frontend, and keyboard focus can be lost after Reconfigure validation. Use the integration entry's Reconfigure menu directly to recover your profile; these frontend findings remain open ([#620](https://github.com/troykelly/homeassistant-emby/issues/620)).

## [0.11.1] - 2026-12-18

### Supported versions
- Home Assistant Core 2026.8.0 is the minimum, with Python 3.14.2 or later. The full offline integration suite passed on this Core version. The artwork fix was also tested on the stable acceptance lane, Core 2026.12.2.
- Emby Server 4.9.1.90 remains the documented minimum and was not tested for this release.
- Emby Server 4.10.2.0 was tested in a disposable setup. All 13 of 13 browser artwork samples decoded fully on each Core version above. This was a source test of the artwork fix; the v0.11.1 release was not installed.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Home Assistant Media can show an empty Emby server with no explanation when no Emby browsing user is selected. In the test setup, selecting a named Emby profile showed the libraries ([#596](https://github.com/troykelly/homeassistant-emby/issues/596)).
- The `#` filter can include titles that start with a letter. Player browsing can also stop at the first 100 results ([#597](https://github.com/troykelly/homeassistant-emby/issues/597)).
- Signed audio requests to the Home Assistant stream proxy returned HTTP 404 on both tested Core versions. The `UserId` URL change below does not repair that proxy failure ([#610](https://github.com/troykelly/homeassistant-emby/issues/610)).

### Fixed
- Discovery and media browse artwork now read the complete Emby image response within the existing size limit. A short network read no longer causes the integration to serve or cache a partial image ([#580](https://github.com/troykelly/homeassistant-emby/issues/580), [PR #606](https://github.com/troykelly/homeassistant-emby/pull/606)).
- Signed media source audio URLs omit `UserId` when no Emby user ID is available, rather than sending an empty value. URLs still include the ID when one is available ([#581](https://github.com/troykelly/homeassistant-emby/issues/581), [PR #607](https://github.com/troykelly/homeassistant-emby/pull/607)).

### Upgrade notes
- If the browser still shows an older, locally cached broken image after the upgrade, hard reload the Home Assistant tab to request the artwork again. This patch fixes truncated artwork, not general media browsing.

### Release verification
- Add a maintainer check that uses native Home Assistant Marketplace to verify upgrade availability and ZIP extraction after publication ([#579](https://github.com/troykelly/homeassistant-emby/issues/579), [PR #605](https://github.com/troykelly/homeassistant-emby/pull/605)). This does not change the integration or verify delivery of v0.11.1 before publication.

## [0.11.0]

### Added
- Map Home Assistant user IDs explicitly to Emby profile IDs per Emby server in YAML under `embymedia.artwork_access` ([#494](https://github.com/troykelly/homeassistant-emby/issues/494), [PR #576](https://github.com/troykelly/homeassistant-emby/pull/576)). For mapped viewers, the artwork proxy requires Emby to confirm item visibility for the mapped profile. Servers without a matching policy keep the previous behavior.
- `allow_unmapped_users` and `allow_shared_urls` independently default to `true`. The first allows authenticated users without mappings; the second allows valid signed URLs without separate viewer authentication. Neither applies a per-profile check to those requests. For restricted artwork, set both to `false`, map authorized users, restart Home Assistant, and check the startup log for unmatched Emby server IDs. See the [configuration guide](https://github.com/troykelly/homeassistant-emby/blob/951e615/docs/CONFIGURATION.md#artwork-access-by-home-assistant-user).

### Supported versions
- Home Assistant Core 2026.8.0 is the minimum, with Python 3.14.2 or later. Core 2026.12.2 is the stable acceptance lane. Both Core versions were tested offline on `86ba780` (same source tree as merged `951e615`): 3,197 passed, 1 skipped, and 100% integration coverage per lane.
- Core 2026.10.4 is a separate offline CI lane; Core 2026.2.3 is a historical test pin and is no longer supported.
- Emby Server 4.9.1.90 remains the documented minimum; it was not tested for this release.
- Emby Server 4.10.2.0 was tested live with one synthetic album on both Core acceptance lanes. All four switch combinations behaved as expected. With both switches off, only the full-access profile received artwork. See the [live source test results](https://github.com/troykelly/homeassistant-emby/issues/494#issuecomment-7826908199). These tests used loopback HTTP and did not verify the release ZIP or playback.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- This policy applies only to the integration's artwork proxy, not to direct Emby access, streams, media browsing, or entity metadata. Use HTTPS with a trusted Emby certificate. Disabling certificate verification can invalidate the profile visibility checks if the connection is intercepted.
- The proxy denies artwork for mapped viewers if it cannot confirm an exact item ID and type in the first 50 results of a profile-scoped search. Unsupported types, missing or overlong item names, and Emby errors or timeouts can hide otherwise permitted artwork. Disabling shared URLs can also hide dashboard artwork that uses them.
- Discovery changes are still unverified against the reporter's library (#554). There is no user-configurable request timeout, and setup still waits for required coordinator refreshes. The blank artwork preview remains unreproduced (#509).

## [0.10.0]

### Breaking changes
- Emby Media now requires Home Assistant Core 2026.8.0 or later and Python 3.14.2 or later (#352). To upgrade from v0.9.21, [back up and upgrade Home Assistant first](https://github.com/troykelly/homeassistant-emby/blob/b40077d/docs/INSTALLATION.md#upgrade-from-home-assistant-before-202680). Keep your existing Emby entries. If you cannot upgrade Core, stay on v0.9.21.
- Core splits clients shared by multiple Emby servers into one device per server. Emby Media links each client device to its own server across reloads without changing entity IDs. Check each client's **Connected via** link and review automations and scripts that target the old shared device ID.

### Fixed
- Restore pause, resume, next track, previous track, and stop for remote-capable Emby Web sessions that match the observed capability pattern: they advertise audio and video playback and the expected general commands, but no playstate commands (#568). Existing capability checks for other clients, volume, shuffle, repeat, and seek still apply.

### Supported versions
- Home Assistant Core 2026.8.0 is the minimum, and Core 2026.12.2 is the current stable version used for acceptance. Both were tested offline on release candidate `2714fd39`: 3,104 passed, 1 skipped, and 100% integration coverage per lane.
- Live tests on [Core 2026.8.0](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7823361832) and [Core 2026.12.2](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7822943021) used source commit `08fe532`, before the Core floor change. [PR #571](https://github.com/troykelly/homeassistant-emby/pull/571) subsequently changed device-link metadata in `entity.py`, not the Emby Web transport code. The final release code and ZIP were not tested live.
- Home Assistant Core 2026.10.4 is a separate offline CI compatibility lane, not the current stable Core. Core 2026.2.3 is a historical test pin only. Core versions below 2026.8.0 and Python versions below 3.14.2 are not supported for v0.10.0.
- Emby Server 4.9.1.90 remains the documented minimum; it was not tested for this release.
- Emby Server 4.10.2.0 was tested live with an isolated Emby Web client and a generated three-track album on both Core lanes above. Album browse, playback, pause, resume, seek, next/previous track, stop, and client reconnect passed. This did not test an Emby Server restart.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- The live playback check covers Emby Web, not other clients. At the minimum Core version, tab closure alone did not reliably mark the player unavailable; full browser-context shutdown and reconnect passed (#362).
- Earlier [live signed artwork proxy load tests](https://github.com/troykelly/homeassistant-emby/issues/494#issuecomment-7822706112) passed. The proxy does not map Home Assistant users to Emby profiles or enforce Emby profile access. Cross-profile artwork isolation remains unverified (#494).
- Discovery changes were not verified live against the reporter's library. There is no user-configurable request timeout, and setup still waits for the required coordinator refreshes (#554). A blank artwork preview remains unreproduced (#509).

### Development
- The devcontainer startup hook restores an existing onboarded Home Assistant configuration with a separate supported Core runtime. It preserves real component directories and reuses an active listener. This development-only change merged in [PR #573](https://github.com/troykelly/homeassistant-emby/pull/573) (`d025320`, #572).

The release workflow packages only the integration directory in `embymedia.zip`, including the versioned manifest. [Issue #569](https://github.com/troykelly/homeassistant-emby/issues/569) tracks verification of the published tag and ZIP separately from the live source tests.

## [0.9.21]

### Supported versions
- Home Assistant Core 2025.11.3 remains the declared minimum. Earlier tests covered it, and it is the minimum CI lane; no v0.9.21 result is claimed here.
- Home Assistant Core 2026.2.3 remains the pinned test version; it was tested with the full offline suite for this release candidate.
- Home Assistant Core 2026.10.4 is the latest Core in the legacy pytest plugin's CI lanes. Earlier tests covered it; no v0.9.21 result is claimed here.
- Home Assistant Core 2026.12.2 passed the full offline suite with the official `pytest-homeassistant` plugin and real Core test fixtures. This is separate from the legacy CI lanes and does not verify a live installation.
- Emby Server 4.9.1.90 remains the documented minimum; it was not tested for this release.
- Emby Server 4.10.2.0 was tested offline with sanitized read-only API fixtures (#524, #559, #565) and a sanitized paused-session WebSocket replay (#493). These are not live acceptance tests.
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- The discovery changes for #554 were not verified live against the reporter's library. There is no user-configurable request timeout, and setup still waits for the required coordinator refreshes.
- On Home Assistant versions before 2026.8, a client reported by two Emby servers appears as one shared device linked to the server set up last (#352).
- No live Emby playback or control acceptance was performed for this release (#362).
- The artwork proxy does not map Home Assistant users to Emby profiles or enforce profile access. Artwork timeout and cross-profile isolation remain unverified for v0.9.21; the earlier signed-proxy load test is historical evidence only and did not establish isolation (#494).
- A blank artwork preview remains unreproduced (#509).

### Fixed
- Media players no longer wait for the first optional discovery refresh. The initial queue runs in the background after platform setup, with at most two users refreshing at a time per config entry; unload cancels that work. The two-user limit does not apply to ordinary polling (#554, #557).
- The Next Up, Continue Watching, Recently Added, and Suggestions lists and the `IsResumable` in-progress count have a 60-second request timeout. Ordinary API requests retain the 30-second default, including the Favorites, played, and playlist counts (#554, #557).

### Tests and CI
- Adapt discovery image tests to the `DeviceInfo` dataclass and support the official Home Assistant pytest plugin (#558, #564).
- Add required Core CI lanes and an offline Emby acceptance matrix. Check that fixture replays exercise the recorded API surfaces and item IDs (#559, #565).
- Add an LLAP fallback for PR reviews when Sonnet capacity is exhausted (#561).

The release workflow packages only the integration directory in `embymedia.zip`, including the versioned manifest. It does not package these notes, test fixtures, or CI files.

## [0.9.20]

### Supported versions
- Home Assistant Core 2025.11.3 is the declared minimum; it was tested on earlier main, not on the v0.9.20 release candidate.
- Home Assistant Core 2026.2.3 is the pinned test version; no test result on the v0.9.20 release candidate is recorded here.
- Emby Server 4.9.1.90 is the documented minimum; it was not tested for this release.
- Emby Server 4.10.2.0 was tested with read-only API fixtures (#524) and a sanitized paused-session WebSocket replay (#493). No live playback or control acceptance matrix passed (#362).
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Issue #554 is partially addressed by PR #555: the global default timeout is now 30 seconds (up from 10 seconds), giving slow library and discovery requests more time. This changes the default for ordinary API requests broadly, not only discovery endpoints; it does not add per-endpoint/configurable timeouts or decouple discovery failures from setup, and is not evidence that the issue is fully resolved.
- Issue #362 remains open: current Home Assistant stable compatibility and authorized live Emby playback/control acceptance are not established.
- Artwork timeout and cross-profile isolation remain unverified (#494). The documented isolation model does not enforce Emby profile access.
- A blank artwork preview remains unreproduced (#509); the troubleshooting guide now specifies evidence to collect.
- On Home Assistant versions before 2026.8, a client reported by two Emby servers appears as one shared device linked to the server set up last (#352).

### Changed
- Raise the default timeout for ordinary Emby API requests from 10 to 30 seconds, addressing the longer library/discovery request duration reported in #554 (PR #555). The increase applies broadly to requests using the global default; stream and artwork timeouts remain independently defined. This is a partial mitigation, not a claim that all of #554 is resolved.

This release contains the timeout change above. No live playback, control, current-Core or profile-isolation acceptance is claimed. The release workflow packages only the integration directory; its ZIP contains the integration and versioned manifest, not these repository notes or docs.

## [0.9.19]

### Supported versions
- Home Assistant Core 2025.11.3 is the declared minimum; it was tested on earlier main, not on the v0.9.19 release candidate.
- Home Assistant Core 2026.2.3 is the pinned test version; no test result on the v0.9.19 release candidate is recorded here.
- Emby Server 4.9.1.90 is the documented minimum; it was not tested for this release.
- Emby Server 4.10.2.0 was tested with read-only API fixtures (#524) and a sanitized paused-session WebSocket replay (#493). No live playback or control acceptance matrix passed (#362).
- Emby Server 4.11 previews were not tested; they remain beta-only and unsupported.

### Known issues
- Issue #362 remains open: current Home Assistant stable compatibility and authorized live Emby playback/control acceptance are not established.
- Artwork timeout and cross-profile isolation remain unverified (#494). The documented isolation model does not enforce Emby profile access.
- A blank artwork preview remains unreproduced (#509); the troubleshooting guide now specifies evidence to collect.
- On Home Assistant versions before 2026.8, a client reported by two Emby servers appears as one shared device linked to the server set up last (#352).

### Documentation and tests
- Documented evidence collection for blank or incomplete now-playing artwork and clarified the artwork timeout and profile-isolation limits (#549, #550, #551).
- Refreshed the stable playback matrix evidence and explicitly retained its blocked live criteria (#552, #362).

The included changes since v0.9.18 are documentation and release-review evidence only. No live playback, control, current-Core or profile-isolation acceptance is claimed. The release workflow packages only the integration directory; its ZIP contains the integration and versioned manifest, not these repository notes or docs.

## [0.9.18]

### Supported versions
- Home Assistant Core 2025.11.3 is the declared minimum. The test suite passed on [earlier main](https://github.com/troykelly/homeassistant-emby/issues/362#issuecomment-7534761709); this version was not tested on the v0.9.18 baseline.
- Home Assistant Core 2026.2.3 is the pinned version tested on [the v0.9.18 main baseline](https://github.com/troykelly/homeassistant-emby/actions/runs/49212124230).
- Home Assistant Core 2026.10.4 was tested on [v0.9.17](https://github.com/troykelly/homeassistant-emby/issues/522#issuecomment-7652503369), not on the v0.9.18 baseline.
- Emby Server 4.9.1.90 is the documented minimum; that version was not tested for this release.
- Emby Server 4.10.2.0: tested with sanitized read-only API fixtures (#524) and a sanitized paused-session WebSocket capture (#493). The earlier [years probe measurement](docs/YEARS_FALLBACK.md) also used this version. There is no full live playback or control acceptance matrix (#362).
- Emby Server 4.11 previews: not tested for this release (beta-only; not supported).

### Known issues
- Before Home Assistant 2026.8, a client reported by two Emby servers appears as one shared device linked to the server set up last (#352). See [Known Issues](docs/KNOWN_ISSUES.md).
- Live artwork isolation for the same item across two profiles remains unverified (#494). A separate report of blank image previews remains open and has not been reproduced (#509).
- No new live-server verification was recorded for diagnostics metrics (#523) or signed discovery image URLs (#529), both introduced in v0.9.17.
- The paused-session regression uses an observed paused snapshot and a derived idle snapshot. The live capture did not observe a pause/resume transition or a paused `PlaybackProgress` frame (#493).

### Documentation and tests
- Recommend Home Assistant Marketplace via **Add from link** on 2026.11 and later. Document HACS migration, legacy HACS, manual ZIP installation, setup, and updates (#527, PR #528). Live installation through Marketplace was not tested for this release.
- Add regression tests for the GitHub AI workflows' LLAP credential wiring, failure when either credential is missing, and no fallback to direct vendor credentials. The workflows themselves did not change (#532, PR #544).
- Add a sanitized Emby `Sessions` WebSocket fixture and regression test. Paused snapshots retain the indexed playback record without adding watch time, and a later idle snapshot removes it (#493, PR #546).

The [changes since v0.9.17](https://github.com/troykelly/homeassistant-emby/compare/v0.9.17...c64ba8e822ae692b4ae88b686382992b1f307f40) are documentation and tests only. The release workflow packages only the integration directory in `embymedia.zip`: the asset has the new manifest version, not the repository documentation, tests, or fixtures. Integration runtime behavior is unchanged.

## [0.9.17] - 2026-12-12

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: tested only for the years probe measurement recorded in docs/YEARS_FALLBACK.md (one run, 2026-12-08). Not otherwise tested.
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Live-server verification is not recorded for #523 (diagnostics metrics) or #529 (signed discovery image URLs).
- On Home Assistant versions before 2026.8, a client reported by two Emby servers remains one shared device linked to the server set up last (#352). See docs/KNOWN_ISSUES.md.

### Fixed
- Diagnostics record WebSocket and coordinator metrics, and the WebSocket metrics clear on remote close (#523).
- Discovery image URLs are signed, so sensor discovery image links load on Home Assistant (#529).

## [0.9.16]

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: tested only for the years probe measurement recorded in docs/YEARS_FALLBACK.md (one run, 2026-12-08). Not otherwise tested.
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Live-server verification remains open for #492 (progress reconciliation) and #515 (transcoding sensor telemetry); these changes are verified by tests, not live-server checks.
- Project-board status synchronization (#442) is automation, not runtime behavior.
- On Home Assistant versions before 2026.8, a client reported by two Emby servers remains one shared device linked to the server set up last (#352). See docs/KNOWN_ISSUES.md.

### Added
- Transcoding sensor telemetry for Emby sessions (#515).

### Changed
- Progress reconciliation uses progress updates to reconcile server state without accumulating stale progress deltas (#492).
- An hourly workflow copies the project-board `Backlog` status to the `Backlog` label, so stale closure exempts these issues. Its first run backfills the open items (#442).
- Client devices link to their server by device registry ID on Home Assistant versions that support it (2026.8 and later), replacing the deprecated `via_device` link. A client reported by two Emby servers gets one device per server, each linked to its own server; identifiers and entity unique IDs do not change (#352).

### Fixed
- On Home Assistant 2026.10, unloading an Emby entry stops its audio transcode sessions, and finished playback releases its session record (#522).

## [0.9.15] - 2026-12-08

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: tested only for the years probe measurement recorded in docs/YEARS_FALLBACK.md (one run, 2026-12-08). Not otherwise tested.
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Live-server verification remains open for #494 (artwork timeout and cross-profile isolation), #493 (pause frames), and #492 (progress-delta wire behavior).
- Project-board status synchronization remains open for #442 (automation, not runtime behavior). Credential reauth (#445) passed live verification against the published v0.9.14 release.
- Open items without implementation: #352 (registry device-link migration design pending), #509 (image preview reproduction), and #515 (transcoding sensor feature request).

### Changed
- Session updates notify only the changed device's entities; playback position timestamps stay stable between unchanged updates (#495; not verified live against an Emby server).
- Release notes now require supported-version and preview declarations (#362). Issue #362 remains open; this entry does not close it.

## [0.9.14] - 2026-12-08

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: tested only for the years probe measurement recorded in docs/YEARS_FALLBACK.md (one run, 2026-12-08). Not otherwise tested.
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Live-server verification is still open for several changes, tracked in #494 (artwork timeouts), #493 (pause frames), #492 (progress deltas) and #495 (session fan-out).
- Home Assistant live verification of credential reauth is open in #445; the project-board status sync is open in #442 (automation, not runtime behavior).
- Open items with no implementation yet: #352 (needs a minimum Home Assistant version decision), #509 (no reproduction), #515 (feature request).

### Changed
- Years fallback probe policy is scoped by server, user, parent and item types. A not-found response stops repeat probes for that scope for the client lifetime; transient errors do not (#490).
- Docs: evaluation of Emby 4.10 home sections (#357) and deferral record for skip-marker actions (#358).

## [0.9.13] - 2026-12-07

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: not tested in this repository (no recorded test evidence).
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Stored entity ids from earlier installs are not renamed (#377 migration is open).
- Live-server verification is not done for several changes; tracked in open issue #374.
- Container paging: a container of exactly 100 items shows an empty next node (tracked in #510).

### Fixed
- Transient server-info handoff is tidied: strict unload test and no leftover from public validate (#464).

## [0.9.12] - 2026-12-06

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: not tested in this repository (no recorded test evidence).
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Stored entity ids from earlier installs are not renamed (#377 migration is open).
- Live-server verification is not done for several changes; tracked in open issue #374.
- Container paging: a container of exactly 100 items shows an empty next node (tracked in #448).

### Fixed
- Playback type checks: now-playing item is type-checked before field reads (#396).
- Structural CI test: exact gate matching and PyYAML declared (#429; test-only).

## [0.9.11] - 2026-12-06

### Supported versions
- Home Assistant: the pinned test version is 2026.2.3. Other versions are not tested in this release.
- Emby Server 4.10.2.0: not tested in this repository (no recorded test evidence).
- Emby Server 4.11 previews: not tested (beta-only; not supported).

### Known issues
- Stored entity ids from earlier installs are not renamed (#377). Migration is open.
- Live-server verification is not done for several changes in this release; tracked in open issue #374.
- Container paging: a container of exactly 100 items shows an empty next node (tracked in #448).

### Fixed
- Requests and bookkeeping: integer seek position, handshake deadline on WebSocket connect, bounded playback bookkeeping (#373 partial, still open); integer seek position (#397) and handshake deadline (#375).
- Tests: library flush boundary test added (#412; test-only).
- Discovery and WebSocket: deleted user cache entries dropped, non-object WebSocket data handled, refresh re-arm guarded, entities unavailable during outage (#394, #395, #403, #404).
- Media: now-playing type checks, transport controls gated on supported commands, entity search aligned with media-source search, playlist/collection/box set children and album/artist letter views paged (#396, #356, #453, #431; #448 partial, tracked there).
- Sensors and services: projection caveat, optional families fetched for enabled consumers, library invalidation coalesced, one-item-per-call guard extended (#465, #366, #364, #459).
- Setup and CI: transient server-info handoff tidied, pinned mypy hook, issue form version fields, release notes gate, structural CI test (#464, #469, #443, #487, #429).


## [0.9.10] - 2026-12-06

### Fixed
- **Ignored devices are applied on every session path** (#329, Fixes). The Ignored devices option is applied on both the polling and WebSocket push paths. Ignored sessions are excluded from published state and from playback tracking, so watch time no longer accrues for them.
  - Matching is by exact device name, case-insensitive, comma-separated. A device name cannot contain a comma.
  - The option description in `strings.json` and the translations now states this.
- **Startup warning from integration tasks is closed as already fixed** (#323). The health-check and WebSocket loops already use the entry-scoped background task API on `main`, so this release has no code change for it.

## [0.9.9] - 2026-12-06

### Fixed
- **Setup and config-flow validation make one authenticated server-info request** (#372, Fixes). Validation and the first refresh reuse a single authenticated `/System/Info` fetch instead of making two or three. The payload is a per-attempt handoff: it is consumed once and released on failure, unload and close. Credentials and hosts never cross config entries.

### Changed (BREAKING behaviour)
- **Bulky discovery list attributes are excluded from recorder history** (#368, PARTIAL; Refs, not closed).
  - Excluded attributes: `items` on the next up, continue watching, recently added and suggestions sensors; `devices` on the connected devices sensor; `plugins` on the plugin count sensor. These are no longer stored in recorder history (`_unrecorded_attributes`).
  - **Unchanged:** scalar state (counts, versions) and the attributes automations rely on stay recorded. Live state still returns the full lists.
  - **Existing history rows are untouched.** History graphs of these list attributes show no new data from this release.
  - **Migration:** no action is needed unless an automation or history graph depends on the recorded history of those list attributes. Such a dependency will see no new rows for them.
  - Issue #368 stays open. It is not closed. Follow-up #465 tracks the review notes.

### Changed (performance)
- **Discovery attributes are projected once per source change and image entities publish only on real transitions** (#368, PARTIAL; Refs, not closed). Discovery sensor attribute lists (`items`) are reused while the source content is unchanged, and rebuilt when it changes or before signed image URLs expire (50 minutes, against a one-hour signature, on a monotonic clock). Unrelated coordinator updates no longer rebuild the lists or their URLs.
  - Discovery image entities publish on availability transitions and (item ID, artwork tag) changes, not on unrelated updates. A tag-only change on the first item refreshes its artwork once.
  - **Not verified live:** recorder row counts and bytes with recorder enabled against a real database and Emby server. Verified only by tests and the entity class attribute.
  - Issue #368 stays open. It is not closed.

## [0.9.8] - 2026-12-06

### Changed (BREAKING behaviour)
- **Multi-target service calls send each operation once, with bounded concurrency** (#371, Fixes). Duplicate targets (the same player as entity and device, or repeated) are resolved once. Operations dedupe by operation semantics: session commands by (server, session); user item actions by (server, user); server-wide, timer and library actions by server (config entry).
  - Before: a player given as entity and device sent two commands; a server-wide refresh over two players on one server sent two refreshes.
  - After: one command or refresh per distinct operation. Distinct session commands all still execute. A server-wide action runs once per server.
  - Concurrency is bounded by `MAX_CONCURRENT_SERVICE_CALLS` (8). A 100-target call peaked at 100 in-flight calls before and 8 after (fake client, measured).
  - **Partial failure is not transactional:** every unique operation is attempted, and the lowest-index (first in target order) error is raised after all finish. A multi-server call can therefore change some servers and not others. Successful operations are not rolled back.
  - **Migration:** no action is needed unless duplicate execution was intended. Automations that relied on duplicate execution will now see one call.
  - **Cancellation:** cancelling the service call cancels in-flight work and starts no new operations. Completed operations are not undone.
  - Unknown targets still fail fast before any command is sent.
  - Not verified live against an Emby server (tests use a fake client).

### Changed (performance)
- **Artwork is cached per scope and fetches are single-flight** (#374, PARTIAL; Refs, not closed). The cache key is (server, requesting or configured user, item, variant, tag), and concurrent requests for the same key share one fetch. Error replies are body-free and never cached. Error body reads are bounded to 4096 bytes. Oversized success bodies stream only after a 200 check.
  - **Not verified live:** timeouts under concurrent load.
  - **Not verified live:** real-user cross-profile isolation.
  - Issue #374 stays open. It is not closed.

## [0.9.7] - 2026-12-06

### Changed (behaviour: accuracy)
- **Playlist, collection and recording counts are exact, taken from the server's total** (#367, PARTIAL). Counts come from `TotalRecordCount`; previously they were the length of the first page, so a 10,001-item library reported 100.
  - **Behaviour change:** counts can rise on libraries larger than one page. This is an accuracy fix, not a regression.
  - The missing-total fallback pages minimal projections and logs a warning when it hits the 200-page cap.
  - Not verified: `Limit=0` on recordings and playlists against a live Emby server.
  - Issue #367 stays open. It is not closed.

### Changed (performance)
- **The years fallback pages through the library and shares in-flight scans per scope** (#370, PARTIAL). Requests use 500-row pages with a stable sort (`SortBy=ProductionYear,SortName`), keep distinct years, share in-flight work per scope (server, user, parent, item types), and do not cache a walk that hit the page cap.
  - Residual: the walk is capped at 100,000 rows. Oldest years beyond the cap are dropped and a WARNING is logged.
  - Not measured: event-loop lag and payload size.
  - Not implemented: a user-scoped grouped response.
  - Issue #370 stays open. It is not closed.

## [0.9.6] - 2026-12-06

### Fixed
- **Media-source search honours the requested media type and class** (#450, Fixes; PR #452). The requested media type and class map through one explicit mapping to Emby item types.
  - Video includes `MusicVideo` and `Video`.
  - Unmapped season, playlist, podcast and genre content types fall back to unfiltered results (documented behaviour).
  - Not verified against a live Emby server or Home Assistant 2026.8+.
  - Not covered: the media-player entity search path still has its own mapping (follow-up #453, not in this release).

## [0.9.5] - 2026-12-06

### Added
- **Emby is exposed in Home Assistant's media-source search** (#353, PARTIAL; PR #449). The media source implements `async_search_media` and is advertised only on Home Assistant versions that provide that contract. Search is limited to the entry's configured user, and results resolve on the selected server.
  - Not covered (issue #353 stays open): media-type filters are ignored (follow-up #450).
  - Not covered: no live Home Assistant 2026.8+ check has been run.

### Fixed
- **Playlists, collections and box sets are expandable from the media source, with their own children** (#354, Fixes; PR #447). Empty and failed containers show no dead tiles.
  - Containers are not paged yet (follow-up #448).

### Changed (BREAKING behaviour)
- **Trailer items are now playable from the media source.** Trailers were previously dead tiles in the media source and were already playable in the player.
- **The Album alias is now expandable in the shared mapping.** This also changes the player's `can_expand` for Album items. Emby does not normally return Album, so this is rarely observed.
- **CollectionFolder and BoxSet are expandable from the media source.** Playlist is expandable-only in the media source and playable in the player, by design.

## [0.9.4] - 2026-12-06

### Changed (BREAKING behaviour)
- **Credential reauthentication and options edits have a single reload owner** (#361, partial; PR #444). The reloading methods are now the single reload owner for credential reauthentication and options edits, and the update listener is removed. Reauthentication uses a single scheduled reload. The options flow uses `OptionsFlowWithReload`.
  - **Behaviour change:** changes to entry data outside the options flow and reauthentication no longer trigger a reload. No in-repo writer relies on that reload.
  - Not yet verified live: Home Assistant live verification is pending (follow-up #445). Issue #361 stays open. It is not closed.
  - Not yet covered (issue #361 stays open): the remaining scope of the issue.

### Changed (metadata and CI)
- **Declared release versions agree, and the issue forms and stale-workflow messages are corrected** (#359, partial; PR #441). `pyproject.toml` is aligned to the manifest version. A release-version agreement check runs in pytest. Home Assistant version fields in the issue forms are exact-version text inputs and accept prereleases. Stale-workflow messages match the real interval, and the Backlog and confirmed labels are exempt. This is metadata and tooling, not a runtime feature.
  - Not yet covered (issue #359 stays open): project-board Backlog status is not synced to a label (follow-up #442).
  - Not yet covered: the integration and Emby version dropdowns still have fixed lists (follow-up #443).

## [0.9.3] - 2026-12-06

### Fixed
- **Replacing an existing key in a full browse cache no longer evicts an unrelated entry** (#360). Only a distinct new key evicts the least-recently-used entry.
- **Watch time keeps fractional seconds until presentation, treats forward jumps above 60 s as seeks, and resets daily at Home Assistant local midnight** (#355, partial; PR #438). Watch time keeps fractional seconds until presentation. A forward position jump above 60 s is treated as a seek and adds no time. The daily rollover uses the Home Assistant local date on each coordinator refresh, so an idle server resets at local midnight.
  - Not yet covered (issue #355 stays open): a listener-level test of the idle sensor reset.
  - Not yet covered: presentation truncates non-exact fractional totals (for example, ten 1.1 s samples present as 10). Both are tracked in follow-up #439.

## [0.9.2] - 2026-12-06

### Fixed
- **Browse paging continues past a full page when the total count is unusable** (#432). A full browse page whose `TotalRecordCount` is missing, `None`, non-numeric, boolean, zero or negative now offers a next page instead of stopping after page 1. Valid counts are unchanged, and a short page still ends paging. A malformed page marker silently falls back to page one (follow-up #435).

## [0.9.1] - 2026-12-06

### Changed (CI)
- **CI test gates run as separate required steps** (#343, partial; PR #428). Ruff check, ruff format check, mypy and pytest with `--cov-fail-under=100` each run as their own required step, so a formatting failure no longer prevents mypy or pytest from running. The job prints the resolved Python, Home Assistant and pytest-homeassistant-custom-component versions. No gate was weakened. This is CI tooling, not a user-facing change.
  - Not yet covered (issue #343 stays open): flow and teardown test repairs, the floor and stable Home Assistant matrix, and HACS alignment (follow-ups #429).

### Fixed
- **Library, letter, year, decade, genre, studio and collection browse views page past 100 items** (#338, partial; PR #430). These views show next and previous navigation nodes, with a page size of 100.
  - Not yet covered (issue #338 stays open): album and artist letter views, playlists, and season or folder paths remain capped (follow-up #431).
  - Known limitation: a missing `TotalRecordCount` stops paging after page 1 (follow-up #432).
  - Browse identifiers without a page marker still open the first page.

## [0.9.0] - 2026-12-06

### Changed (BREAKING behaviour)
- **Media player clear is no longer advertised and raises an error without sending Stop** (#356, PR #424). `media_player.clear_playlist` now raises `HomeAssistantError` and sends no command, so the queue is preserved. Previously it sent Stop, which does not establish that the client removed its queue. Migration: use `media_player.media_stop` to stop playback, and do not rely on a clear control. The public `embymedia.clear_queue` service still sends Stop and is documented as stopping playback, not clearing the queue; its removal or failure is tracked in #425.
- **Shuffle and repeat controls are shown only when the client lists the command.** The media player advertises shuffle only when the session's `SupportedCommands` includes `SetShuffleQueue`, and repeat only when it includes `SetRepeatMode`. The reported repeat and shuffle state is exposed on the entity (`repeat` and `shuffle`, `None` when unreported).
- **Video playback is negotiated through PlaybackInfo from the configured settings** (#345, PR #426). The configured direct play, bitrate and container now change the request. A PlaybackInfo call is made per video resolve. A playback that cannot be negotiated raises a named error instead of returning a static URL. Direct play serves the original file, so its MIME type follows the source container. A transcode serves the configured container.
  - Not verified live: unscoped PlaybackInfo on a real server, and the `MaxAudioBitRate` and `MaxStreamingBitrate` stream parameters.
  - **Migration:** check automations and dashboards that expect the old static video URL, because the resolved URL and its failure mode now differ. Review traces after upgrade.

### Fixed
- **Video playback negotiates through PlaybackInfo using the configured direct play, bitrate and container** (#345, PR #426). Unscoped entries omit `UserId`. An unknown or missing container logs a warning and falls back to `video/mp4`, with no URL or credential logged.
- **Media player clear is partial: clear-as-queue-empty is not implemented** (#356, partial; PR #424). The clear control is removed and raises an error, so it does not empty the queue. The public `embymedia.clear_queue` service still sends Stop and is documented as stopping playback, not clearing the queue. Its removal or failure is tracked in #425. Issue #356 stays open. It is not closed.

## [0.8.9] - 2026-12-06

### Changed (BREAKING behaviour)
- **Remote command sequences and notifications now raise an error on delivery failure** (#346, PR #419). This is a **breaking change for automations that relied on continue-on-error behaviour**.
  - A remote `send_command` sequence or repeat stops at the first failed command. The remaining commands are not sent and a `HomeAssistantError` is raised, for example "after 1 of 2 commands".
  - A failed notification (`notify` / `async_send_message`) raises a `HomeAssistantError` instead of logging and returning. Successful sends and successful sequences are unchanged.
  - **Migration:** automations that should keep running after a failed command or notification must opt in explicitly. Set `continue_on_error: true` on the action, or handle the failure with an error-handling step. Automations that relied on the old silent behaviour will now fail visibly.

### Fixed
- **Audio sessions are keyed by config entry, bounded, and cleaned up on unload** (#347, partial; PR #420). The audio session registry is keyed by config entry, capped at 50 sessions, and expires entries after a TTL of 3600 s on a monotonic clock. Each entry's sessions are cleaned up through its owning client on unload, and unload is guarded.
  - Known limitation: a still-tracked, unexpired audio session is not stopped on unload (follow-up #421).
  - Known limitation: completion-based retirement is not implemented (follow-up #422).
  - Not yet covered (issue #347 stays open): this is a partial fix. Issue #347 is not closed.

## [0.8.8] - 2026-12-06

### Fixed
- **Shared HTTP session applies explicit request deadlines to ordinary requests** (#375, partial; PR #415). Ordinary GET, POST and DELETE requests on the shared HTTP session now carry an explicit request deadline. Streams keep idle-based limits. The outage health warning logs once per outage and resets on any successful contact.
  - Known regression risk: a 10 s hard total on ordinary GETs may cut large unpaged library queries.
  - Discovery section warnings still log on every poll.
  - Not yet covered (issue #375 stays open): the remaining scope of the issue, including paging for large library queries.

- **Playback bookkeeping is keyed by device and play session and is retired on stop or when the server snapshot drops it** (#373, partial; PR #416). Bookkeeping is retired on `PlaybackStopped`, on `SessionEnded` for the device, or when the authoritative snapshot no longer lists the session. Stale retention uses a monotonic clock. A device that the snapshot lists as playing is never reaped by age.
  - Known limitation: live-server verification of pause frames is outstanding.
  - Not yet covered (issue #373 stays open): live-server verification of pause frames.

## [0.8.7] - 2026-12-06

### Performance
- **Library change bursts coalesce into one flush per burst** (#364, partial; PR #411). A burst of library changes schedules one entry-owned flush: one timer, one browse-cache clear and O(users) invalidation per flush, and one follow-up if changes arrive during a refresh. Documented latency bound is 5 s plus one refresh. The external library event still fires per frame.
  - Not yet covered (issue #364 stays open): the timer-boundary test is tracked in #412.

- **Sensor and discovery families are fetched only for enabled consumers** (#366, partial; PR #413). Disabled optional sensor and discovery families are not fetched. Enabling an entity reloads the entry. Disabling an entity does not reload the entry, so a disabled family keeps polling until the next setup.
  - Not yet covered (issue #366 stays open): acceptance measurements and concurrency.

## [0.8.6] - 2026-12-05

### Changed
- **Unchanged session frames are no longer re-published to every listener** (#363, partial; PR #408). Session state updates that did not change are no longer fanned out to every listener. In the mocked 100-frame replay, listener callbacks for unchanged frames dropped from 6,300 to 0.
  - Not yet covered (issue #363 stays open): position interpolation, per-entity fan-out reduction, and per-client isolation.

### Fixed
- **Progress updates trigger REST reconciliation only when push is unhealthy** (#365, partial; PR #409). Progress reconciliation runs through the 2 s debounce only when the push channel is unhealthy. Data freshness is `max(5 s, 2 x interval)`, measured on a monotonic clock. The recovery path for #326 is unchanged.
  - Not yet covered (issue #365 stays open): live-server and wire-level verification, and safe local progress deltas.

## [0.8.5] - 2026-12-05

### Changed (BREAKING behaviour)
- **BREAKING (behaviour): video stream resolution and entity service calls use the configured Emby user only** (#401). Follow-up to #340.
  - Video stream URLs now carry the configured user's `UserId`. Previously they carried no user identity. An unscoped entry sends no `UserId`.
  - **Service contract change:** service calls that omit an explicit `user_id` (for example `play_similar`, `play_instant_mix`, `mark_played`, `mark_unplayed`, `add_favorite`, `remove_favorite`) now act as the entry's configured user, never as the entity's active session user. An entry with no configured user, or a session with a different user, no longer borrows that session's user.
  - **Migration:** if service calls relied on the active session's user, either pass `user_id` explicitly on each call, or remove and re-add the Emby integration entry and choose the intended Emby user during setup.

## [0.8.4] - 2026-12-05

### Fixed
- **Entity state resumes after the Emby server restarts** (#326). Entity state refreshes after the Emby server returns, and the refresh timer is re-armed after a WebSocket drop.
  - Known limitation: verified against a mock server, not a live server restart.

- **Single-flight GET cancellation is isolated and shared results always settle** (#369). Cancelling one caller of a shared in-flight GET no longer cancels the request for the other callers. Shared results always settle, and pending requests are drained when the client closes.

### Changed
- **BREAKING (behaviour): library browsing, search and playback resolution use the configured Emby user only** (#340). Previously the integration used the user of whichever client was active first. Artwork and video stream resolution are not yet scoped and are tracked in #401.
  - An entry with **no configured user** (admin context) now shows **no libraries** in the media browser, and does not use the first active session's user. Migration: remove and re-add the Emby integration entry, choosing the Emby user whose libraries should be shown during setup.
  - A configured user that is **deleted** on the server now returns an actionable error asking you to fix the configuration. It does not fall back to another user. Migration: remove and re-add the Emby integration entry, choosing a user during setup.
  - The configured user is read from the entry data, then options. If the data key is present (even empty), options are not consulted.
  - Service calls that omit an explicit `user_id` still use the entity's session user (unscoped service identity, tracked in #401).

## [0.8.3] - 2026-12-05

### Added
- **Media stream codec, channel layout and display title are exposed as media player attributes** (#334). While playing, the media player state includes the stream codec, channel layout and display title from Emby's MediaStreams. Malformed MediaStreams payloads are skipped.
  - Known limitations: these attributes are recorded in recorder history; the field names have not been verified against a live Emby server. Follow-ups are tracked in #394, #395, #396 and #397.

## [0.8.2] - 2026-12-05

### Fixed
- **WebSocket user events are parsed and invalidation is scoped to the affected user** (#348). Documented `UserDataChanged` and `UserDeleted` payloads are parsed, cache invalidation applies only to the affected user, and blank ids are ignored. Malformed or non-object payloads are logged and skipped without disconnecting.
  - Known limitations (follow-ups, not in this release): removing a deleted user from the discovery cache is not yet done; non-dict `Data` on other WebSocket message types is not yet handled.
- **Device conditions work with Home Assistant's condition contract** (#350). The device-condition factory returns a callable checker through Home Assistant's dispatcher, as Home Assistant expects (the platform checker is not awaited).
- **Diagnostics are exported by normalized route, fail-closed** (#351). Endpoints are normalized when recorded: query strings are dropped, and every path segment not in a fixed Emby route allow-list is replaced with `{id}`. Totals, latency and errors stay per route.
  - Known trade-off: an allow-listed word that appears in an id slot stays visible (for example `/Users/Items/Items`).
  - Other exported identifiers (now-playing item IDs, device IDs) are out of scope for this change.

## [0.8.1] - 2026-12-05

### Fixed
- **Configured polling intervals and WebSocket option are honoured at setup** (#344). Setup passed literal default server and library intervals to their coordinators, so the chosen values were ignored. Setup now uses the effective entry settings (options override data, then defaults). Disabling WebSocket also no longer starts a connection or retry task; polling still updates sessions. Re-enabling it establishes one connection.
- **Adaptive polling (documented behaviour, not overridden):** while the WebSocket is connected, the session coordinator polls every `WEBSOCKET_POLL_INTERVAL` (60 s) and the library coordinator every `WEBSOCKET_LIBRARY_SCAN_INTERVAL` (6 h), instead of the configured scan and library intervals. Real-time events drive refreshes in that state. On disconnect, both coordinators return to the configured intervals. The configured values are the polling fallback and apply whenever the WebSocket is off or disconnected.
- **Playback and volume requests use the documented Emby shape** (#349). Play, queue and resume commands send their parameters as query parameters on `POST /Sessions/{id}/Playing`. Volume, mute and remote commands use the GeneralCommand envelope on `POST /Sessions/{id}/Command`. SetVolume and other GeneralCommand arguments are sent as strings. Not verified against a live server.
- Setup tolerates server errors in discovery sections so it does not retry (#332). This shipped in 0.8.0; it is listed here for traceability.

## [0.8.0] - 2026-12-05

### Changed (BREAKING)
- **Admin actions require an explicit Emby server and administrator access** (#341). `restart_server`, `shutdown_server` and `run_scheduled_task` previously acted on the first loaded Emby server. They now require a `config_entry` target, and Home Assistant registers them as admin-required services.
  - There is **no implicit single-server fallback**. A call without a target fails, even when only one Emby server is configured.
  - A missing, unknown, other-integration, disabled, setup-retry or unloaded target fails with an error that lists the configured Emby servers, before any call is sent to Emby.
  - Non-admin and unknown Home Assistant users are rejected by Home Assistant. Automations and system-initiated calls with no user context are still allowed.
  - **Migration:** in the UI, choose the Emby server in the action's target selector. In YAML, set `data.config_entry` to the Emby server's config entry ID, for example `data: { config_entry: 01J... , task_id: RefreshGuideTask }`. The entry ID is NOT shown on the device page; the selector and the error message list the IDs.
  - After upgrading, check the traces of any automation or script that calls these actions. Calls without a target now fail.

### Fixed
- Setup no longer retries forever when one Emby discovery section returns a server error; the affected section is empty until the server recovers (#332).

## [0.7.1] - 2026-12-05

### Fixed
- Emby server API key no longer appears in artwork URLs; artwork is served through a signed Home Assistant proxy (#380, partial #342).
- Emby server API key no longer appears in stream and playback URLs; playback URLs are signed and item-bound, and the key is sent only in a request header (#381, closes #342).
- WebSocket handshake failures no longer log the connection URL or key (#381).

## [0.7.0] - 2026-12-05

### Fixed
- **Startup blocked by long-running coordinator loops**: health check and websocket receive loops now run as Home Assistant background tasks (#323, #331; PR #378)
- **CI test environment pinned to Home Assistant 2026.2.3**: test stubs matched to the pinned version; manifest no longer lists aiohttp (Hassfest) (PR #376)

### Technical
- Test suite and coverage gate green (100%)

### Known issues
- Entity IDs for media players and buttons are doubled on Home Assistant 2026.2 and later; the fix is deferred and tracked in #377.

## [0.6.0] - 2026-01-11

### Fixed
- **Reinstallation Fails with Duplicate unique_id** (#312)
  - Added final duplicate check in config flow before entry creation to prevent race conditions (#314)
  - Config flow now aborts with `already_configured` if entry with same unique_id is created between steps
  - Verified Home Assistant framework properly handles orphaned entries via SETUP_RETRY state (#316)
  - Setup cancellation now handled gracefully by HA framework (#315)

### Added
- **Comprehensive Reinstallation Tests** (#317)
  - Full install-unload-remove-reinstall cycle tests
  - Concurrent configuration attempt handling
  - Partial unload recovery scenarios
  - Multiple server reinstallation tests
  - Edge case tests for rapid install/uninstall cycles

### Technical
- 1888 tests with 100% code coverage
- Improved config flow robustness for HA 2026.3+ compatibility

## [0.5.1] - 2026-01-10

### Fixed
- **Device Triggers Not Firing** (#285)
  - Fixed device triggers (playback_started, playback_stopped, etc.) not firing when session updates came through the polling path
  - Events now fire reliably from both polling and WebSocket paths
  - Added edge case handling: fire playback_started for new sessions that are already playing

### Technical
- 1864 tests with 100% code coverage
- Fixed HA 2025 test compatibility for options flow
- Fixed type inference in coordinator_sensors.py

## [0.5.0] - 2026-01-10

### Added
- **Efficiency Optimizations** (#287-#296)
  - WebSocket-aware polling: Disable polling when WebSocket is stable, resume on disconnect (#287)
  - Discovery data caching with 30-minute TTL and WebSocket invalidation (#288)
  - Extended library polling interval (10x) when WebSocket is active (#289)
  - Request coalescing for concurrent identical API requests (#290)
  - Batch user API calls: consolidate per-user counts into single request (#291)
  - Configurable polling intervals via options flow (#292)
  - API call metrics in diagnostics (#293)
  - `always_update=False` on all DataUpdateCoordinators (#295)
  - `PARALLEL_UPDATES` on all entity platforms (#296)

### Documentation
- Added ARCHITECTURE.md with system design overview (#294)
- Added EFFICIENCY.md documenting optimization strategies (#294)

### Technical
- 1863 tests with 100% code coverage

## [0.4.1] - 2025-11-30

### Added
- **Playing Sessions Sensor** (#276)
  - New sensor: `sensor.{server}_playing_sessions` - Count of currently playing sessions
  - Proper translations for sensor name and state attributes

### Fixed
- **Artist Count Accuracy** (#277)
  - Artist count sensor now uses dedicated `async_get_artist_count` API for accurate counts
  - Added workaround for BoxSet (collections) count always returning zero from Emby API

### Changed
- Migrated to GitHub Issues/Projects workflow for project management (#278)
- Added GitHub issue templates with AI-powered triage support (#275)

## [0.4.0] - 2025-11-29

### Added
- **Enhanced WebSocket Events** (Phase 21)
  - New event: `embymedia_library_updated` - Fires when items are added/updated/removed from libraries
  - New event: `embymedia_user_data_changed` - Fires when favorites, played status, or ratings change
  - New event: `embymedia_notification` - Forwards Emby server notifications to Home Assistant
  - New event: `embymedia_user_changed` - Fires when user accounts are updated or deleted
  - TypedDicts: `EmbyLibraryChangedData`, `EmbyUserDataChangedData`, `EmbyNotificationData`, `EmbyUserChangedData`
  - Automatic browse cache invalidation on library changes
  - Debounced library coordinator refresh (5-second delay) on library changes
  - Documentation with example automations in docs/AUTOMATIONS.md

- **Server Administration** (Phase 20)
  - New service: `embymedia.run_scheduled_task` - Trigger any scheduled task on demand
  - New service: `embymedia.restart_server` - Restart the Emby server (requires admin)
  - New service: `embymedia.shutdown_server` - Shutdown the Emby server (requires admin)
  - New sensor: `sensor.{server}_plugins` - Plugin count with full plugin list in attributes
  - New button: `button.{server}_run_library_scan` - Quick trigger library scan
  - API methods: `async_run_scheduled_task`, `async_restart_server`, `async_shutdown_server`, `async_get_plugins`

- **Collection Management** (Phase 19)
  - New service: `embymedia.create_collection` - Create new collections (BoxSets)
  - New service: `embymedia.add_to_collection` - Add items to existing collections
  - New service: `embymedia.remove_from_collection` - Remove items from collections
  - New sensor: `sensor.{server}_collections` - Shows collection count (requires user_id configuration)
  - API methods: `async_create_collection`, `async_add_to_collection`, `async_remove_from_collection`, `async_get_collections`
  - TypedDicts for collection API type safety

- **Person Browsing** (Phase 19)
  - Browse actors, directors, writers in movie libraries
  - View person filmography - see all movies/shows featuring a person
  - Person images displayed when available
  - API methods: `async_get_persons`, `async_get_person_items`

- **Tag Browsing** (Phase 19)
  - Browse user-defined tags in movie libraries
  - Filter movies by tag to view tagged content
  - API methods: `async_get_tags`, `async_get_items_by_tag`
  - Cached tag lists for improved performance

- **Enhanced Movie Library Categories**
  - "People" category added to movie library browser
  - "Tags" category added to movie library browser

- **User Activity & Statistics** (Phase 18)
  - New sensor: `sensor.{server}_last_activity` - Most recent server activity with details
  - New sensor: `sensor.{server}_connected_devices` - Count of registered devices with device list
  - Activity log API: `async_get_activity_log` - Fetch server activity entries
  - Device management API: `async_get_devices` - List all registered devices
  - TypedDicts for activity and device API type safety

- **Playlist Management** (Phase 17)
  - New service: `embymedia.create_playlist` - Create new Audio or Video playlists
  - New service: `embymedia.add_to_playlist` - Add items to existing playlists
  - New service: `embymedia.remove_from_playlist` - Remove items from playlists using PlaylistItemId
  - New sensor: `sensor.{server}_playlists` - Shows playlist count (requires user_id configuration)
  - TypedDicts for playlist API type safety

- **Code Quality & Performance Optimization** (Phase 22)
  - Parallel API calls for coordinator data fetching (discovery, server, library)
  - Streaming image proxy for efficient memory usage
  - Playback session memory cleanup to prevent memory leaks
  - BLAKE2b hash algorithm replacing MD5 for cache keys
  - Parallel service execution for non-dependent operations
  - Optimized web player detection with O(1) lookup
  - Configurable WebSocket session interval option
  - Enhanced error handling with specific exception types

- **Enhanced Playback** (Phase 14)
  - New service: `embymedia.clear_queue` - Clear playback queue
  - New attribute: `similar_items` - List of similar content on media players
  - Queue attributes: `queue_items`, `queue_position`, `queue_total`

### Changed
- Replaced MD5 with BLAKE2b for cache key hashing (improved security)
- Replaced broad exception handling with specific exception types
- Extracted letter browsing helper for code reuse
- Image proxy now uses streaming for better memory efficiency

### Technical
- 1649 tests with 100% code coverage
- Internationalization: 9 language translations added

## [0.3.0] - 2025-11-27

### Added
- **Dynamic Transcoding for Universal Media Playback** (Phase 13)
  - Universal audio endpoint for maximum device compatibility
  - Predefined device profiles for different playback scenarios
  - Transcoding session management with proper lifecycle handling
  - PlaybackInfo API methods for querying playback capabilities and stream URLs
  - Device ID generation functions for transcoding sessions

### Fixed
- **Audio-only Device Compatibility**: Media browsing now uses MIME type prefixes (`audio/`, `video/`) instead of MediaType constants, allowing audio-only Cast devices (Sonos, etc.) to see and play music content
- **Audio Playback**: Fixed empty UserId in universal audio endpoint causing playback failures

### Technical
- Added `homeassistant-stubs` to test dependencies for consistent mypy behavior between local development and CI
- 1102 tests with 100% code coverage

## [0.2.2] - 2025-11-27

### Fixed
- **Artist Browsing**: Clicking on an artist in the media browser now correctly shows their albums instead of attempting playback
  - Added `musicartist` and `musicalbum` to expandable types
  - Added artist content type handler to fetch albums via `async_get_artist_albums` API

## [0.2.1] - 2025-11-27

### Added
- **Studio/Network Browsing** - Browse movies and TV shows by studio or network
  - Movies > Studio shows list of production studios
  - TV Shows > Studio shows list of networks/studios
- **Enhanced Music Library Browsing** - Full category navigation for music libraries
  - Artists A-Z letter navigation
  - Albums A-Z letter navigation
  - Genre browsing with albums
  - Playlist browsing

### Fixed
- Fixed "Unknown error" when browsing movies by year in media source
- Fixed "Unknown error" when browsing TV shows by year in media source
- Fixed year browsing when Emby `/Years` endpoint fails (automatic fallback to extracting years from items)
- Improved error handling in media source browsing with descriptive messages
- Synchronized media source browsing features with media player entity browsing

## [0.2.0] - 2025-11-26

### Added
- **Sensor Platform** (Phase 12)
  - Binary sensors for server status:
    - `binary_sensor.{server}_connected` - Server connectivity
    - `binary_sensor.{server}_pending_restart` - Restart required indicator
    - `binary_sensor.{server}_update_available` - Update availability
    - `binary_sensor.{server}_library_scan_active` - Library scan status with progress attribute
  - Numeric sensors for server statistics:
    - `sensor.{server}_server_version` - Server version (diagnostic)
    - `sensor.{server}_running_tasks` - Active scheduled tasks count
    - `sensor.{server}_active_sessions` - Connected client count
  - Library count sensors (1-hour polling):
    - `sensor.{server}_movies` - Total movie count
    - `sensor.{server}_tv_shows` - Total TV series count
    - `sensor.{server}_episodes` - Total episode count
    - `sensor.{server}_songs` - Total song count
    - `sensor.{server}_albums` - Total album count
    - `sensor.{server}_artists` - Total artist count
  - New coordinators for sensor data:
    - `EmbyServerCoordinator` - Server info polling (5-minute interval)
    - `EmbyLibraryCoordinator` - Library counts polling (1-hour interval)
  - `EmbyRuntimeData` class to manage multiple coordinators

### Technical
- 941 tests with 100% code coverage
- TypedDict definitions for sensor API responses
- Backward-compatible runtime_data structure

### Fixed
- Release workflow permissions for uploading zip artifacts

## [0.1.0] - 2025-11-26

### Added
- Initial release of Home Assistant Emby Media integration
- Media player entities for Emby clients with full playback control
- Real-time state updates via WebSocket connection
- Media browsing support for all Emby library types:
  - Movies (A-Z, year, decade, genre, collections)
  - TV Shows (A-Z, year, decade, genre, seasons, episodes)
  - Music (artists, albums, genres, playlists)
  - Live TV channels
  - Playlists and collections
- Media source provider for cross-player playback
- Voice assistant search support (`async_search_media`)
- Image proxy for authenticated media artwork
- Config flow with connection validation
- Options flow for customizable settings:
  - Scan interval (5-300 seconds)
  - WebSocket enable/disable
  - Device filtering
  - Transcoding options (direct play, container, bitrate)
  - Entity name prefix toggles ("Emby" prefix per entity type)
- Multiple users support with per-user libraries
- Custom services:
  - `embymedia.send_message` - Display notifications on clients
  - `embymedia.send_command` - Send navigation commands
  - `embymedia.mark_played` / `embymedia.mark_unplayed` - Manage watch status
  - `embymedia.add_favorite` / `embymedia.remove_favorite` - Manage favorites
  - `embymedia.refresh_library` - Trigger library scan
- Device triggers for automation:
  - Playback started/stopped/paused/resumed
  - Session connected/disconnected
  - Media changed
- Diagnostics download for troubleshooting
- Remote entity for navigation commands
- Notify entity for on-screen messages
- Button entity for server actions

### Technical
- Python 3.13+ support (Home Assistant 2025.x)
- 100% test coverage with 815+ tests
- Strict type checking with mypy
- TypedDict definitions for all API responses
- WebSocket with exponential backoff reconnection
- Browse cache with LRU + TTL for performance
- Graceful degradation on partial failures

[Unreleased]: https://github.com/troykelly/homeassistant-emby/compare/v0.19.0...HEAD
[0.19.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.18.1...v0.19.0
[0.18.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.18.0...v0.18.1
[0.18.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.17.3...v0.18.0
[0.17.3]: https://github.com/troykelly/homeassistant-emby/compare/v0.17.2...v0.17.3
[0.17.2]: https://github.com/troykelly/homeassistant-emby/compare/v0.17.1...v0.17.2
[0.17.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.17.0...v0.17.1
[0.17.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.12.1...v0.13.0
[0.12.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.11.1...v0.12.0
[0.11.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.10.0...v0.11.0
[0.10.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.9.21...v0.10.0
[0.9.7]: https://github.com/troykelly/homeassistant-emby/compare/v0.9.6...v0.9.7
[0.6.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/troykelly/homeassistant-emby/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/troykelly/homeassistant-emby/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/troykelly/homeassistant-emby/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/troykelly/homeassistant-emby/releases/tag/v0.1.0
