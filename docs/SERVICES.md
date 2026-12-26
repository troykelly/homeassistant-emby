# Services Reference

This document describes all services provided by the Emby Media integration.

## Table of Contents

- [Standard Media Player Services](#standard-media-player-services)
- [Playback Compatibility](#playback-compatibility)
- [Remote Entity Services](#remote-entity-services)
- [Notify Entity Services](#notify-entity-services)
- [Button Entity Services](#button-entity-services)
- [Custom Emby Services](#custom-emby-services)
- [Service Targeting](#service-targeting)

---

## Server library and audiobook actions

These three actions **require a response**. Target exactly one loaded **Emby Server** HA device, not a client device, area, entity or Emby ID. From a selected Emby player, follow its entity registry `device_id` to the client device's `via_device_id`. Verify that the parent has the `embymedia` server identifier for that entry. If there is no unambiguous parent, ask the user to choose a server. Reads also work with no connected player.

Example authenticated Home Assistant WebSocket message:

```json
{
  "id": 10,
  "type": "call_service",
  "domain": "embymedia",
  "service": "library_query",
  "target": {"device_id": "HA_SERVER_DEVICE_ID"},
  "service_data": {"view": "libraries", "limit": 25},
  "return_response": true
}
```

Read `result.response`. Reuse the target and increment the message ID for each request. Use only IDs returned for that server and profile (1–128 ASCII letters, digits, underscores or hyphens). Never supply `user_id`. These actions require an active, non-system HA user and an enabled configured browsing profile. Non-admins need read access to all enabled Emby entities on the server device (control for playback); if none are available only admins qualify. An artwork profile mapping must match the configured profile; unmapped callers must be allowed by the configured policy. A signed image is not authorization to browse.

### embymedia.library_query

Each page has `items`, `offset` (default 0, maximum 100000), `limit` (default 25, range 1–50), `next_offset` and `supported`. Use the returned next offset until null, even if a page is short. An unsupported view is distinct from an empty result.

| View | Example `service_data` or usage |
| --- | --- |
| `libraries` | Omit `library_id`. All other views require it. |
| `children` | `{"view":"children","library_id":"42"}` for the root; add `"parent_id":"59"` for a folder, series, season, artist or album. |
| `genres` | Choose a genre, then request `children` with `genre_id` **instead of** `parent_id`. |
| `artists` | Browse artists, then use `children` for albums and tracks. |
| `recent` | Recently added items, newest first. |
| `continue_watching`, `continue_listening` | Resumable video or audio from this profile, ordered by last play. |
| `recommendations` | Movie libraries only, when supported and verifiable. At most five categories of 20, deduplicated. |

Rows contain `id`, `title`, `type`, `collection_type`, `playable`, `container` and `artwork`. Optional fields include `overview`, `year`, `index`, `parent_index`, `artist`, `album`, `author`, `narrator`, `series`, `duration_seconds`, `position_seconds` and `played`. Treat text as plain text. Missing fields are unknown; optional unsafe text is omitted and long descriptions are truncated. Membership checks are bounded (up to 250 matching candidates); ambiguous or unverified selections may fail. Requery rather than falling back to an unscoped lookup.

`artwork.primary` and `artwork.backdrop` are optional, short-lived HA-relative image proxy paths. Keep the complete signed path on the current HA origin, never log or persist it, and refresh metadata on expiry. Where policy requires authentication use an authenticated same-origin HA request; show a placeholder on denial. Do not construct paths from a parent ID. A folder may have a cover even when a track has none.

### embymedia.library_item

Use `{"library_id":"42","item_id":"63"}`. The response includes `item`, `chapters` (zero-based `index`, `title`, `start_seconds`) and `capabilities`. Follow `children` through book folders to individual ordered audio parts. Native audiobook libraries and generic mixed/folder libraries named **Audio books** or **Audiobooks** are classified as `audiobooks`; ordinary music libraries are not. Resume is per playable part. Emby may expose chapters for native books but not the same files in mixed libraries. Missing, malformed or oversized chapter tables (over 1000) are not selectable.

### embymedia.play_audiobook

```yaml
action: embymedia.play_audiobook
target:
  device_id: HA_SERVER_DEVICE_ID
data:
  library_id: "42"
  item_id: "63"
  player_entity_id: media_player.living_room
  mode: chapter
  chapter_index: 1
response_variable: book_request
```

Use `mode: start` for the beginning or `mode: resume` for an unfinished saved position; omit `chapter_index` for both. Select only modes enabled by `capabilities.start`, `resume` or `chapter`. These describe the item, not a guarantee of client support. `seek`, `speed` and `bookmark` are false for this API. No arbitrary offsets or stream URLs are accepted.

The player must be controllable by the caller and have one active, unshared, remote-controllable audio session on this entry and profile. The action rejects changed or ambiguous targets; it never chooses a different player. `{"requested":true,"position_seconds":42}` means Emby accepted the request, not that the client honored the position. Check the selected player for actual playback. Existing movie and music playback actions are unchanged.

## Standard Media Player Services

These are Home Assistant standard services that work with Emby media player entities.

### media_player.media_play

Resume playback on a paused player.

```yaml
service: media_player.media_play
target:
  entity_id: media_player.living_room_tv
```

### media_player.media_pause

Pause current playback.

```yaml
service: media_player.media_pause
target:
  entity_id: media_player.living_room_tv
```

### media_player.media_stop

Stop playback completely.

```yaml
service: media_player.media_stop
target:
  entity_id: media_player.living_room_tv
```

### media_player.media_play_pause

Toggle between play and pause.

```yaml
service: media_player.media_play_pause
target:
  entity_id: media_player.living_room_tv
```

### media_player.media_next_track

Skip to the next item in queue.

```yaml
service: media_player.media_next_track
target:
  entity_id: media_player.living_room_tv
```

### media_player.media_previous_track

Go back to the previous item.

```yaml
service: media_player.media_previous_track
target:
  entity_id: media_player.living_room_tv
```

### media_player.media_seek

Seek to a specific position.

```yaml
service: media_player.media_seek
target:
  entity_id: media_player.living_room_tv
data:
  seek_position: 300  # Seconds from start
```

### media_player.volume_set

Set volume level (0.0 to 1.0).

```yaml
service: media_player.volume_set
target:
  entity_id: media_player.living_room_tv
data:
  volume_level: 0.5  # 50%
```

### media_player.volume_up / volume_down

Adjust volume incrementally.

```yaml
service: media_player.volume_up
target:
  entity_id: media_player.living_room_tv
```

### media_player.volume_mute

Mute or unmute audio.

```yaml
service: media_player.volume_mute
target:
  entity_id: media_player.living_room_tv
data:
  is_volume_muted: true
```

### media_player.play_media

Play specific media content.

```yaml
service: media_player.play_media
target:
  entity_id: media_player.living_room_tv
data:
  media_content_type: movie
  media_content_id: "item_id_from_emby"
```

**Content Types:**
- `movie` - Play a movie
- `tvshow` - Play a TV episode
- `music` - Play a music track
- `video` - Generic video
- `audio` - Generic audio
- `playlist` - Play a playlist
- `channel` - Play a Live TV channel

### media_player.clear_playlist

**Not supported.** Emby has no verified queue-clear command, so this entity does not advertise the clear feature and calling this service raises an error. It does not send Stop as a substitute and does not change the queue. To stop playback, use `media_player.media_stop`. Tracked in #425.

## Playback Compatibility

This table describes the integration's routes and capability checks, not a guarantee for each Emby client or device. **Web browser** here means Home Assistant's Media Source playback target, not a separate, native Emby Web session.

| Capability | HA Media Source: Web browser | Emby `media_player` entity | Emby `remote` entity |
|---|---|---|---|
| Select and play media | Resolve a media item to a stream for HA's browser player. | `media_player.play_media` targets a real Emby session. Supported requests can enqueue media. | No source picker or queue action. Navigation can select what the Emby client displays. |
| Play, pause, stop, previous and next | Use the controls the HA browser player offers. | Feature flags follow the session's Playstate commands, or the general-command fallback for known capability profiles. Dispatch uses `/Sessions/{id}/Playing/{command}`. HA implements `media_play_pause` with play or pause based on state. | No Playstate route. `remote.send_command` sends argument-free General commands only. |
| Seek | Use the timeline in HA's browser player; see [Seeking within browser playback](#seeking-within-browser-playback). | Requires reported `CanSeek`. `media_seek` sends `Playing/Seek` with `SeekPositionTicks` in the query. | Not supported. |
| Volume, steps, mute | Use the HA browser player's controls. | `volume_set` requires `SetVolume`. HA derives volume steps from the reported level and volume set. `volume_mute` requires both `Mute` and `Unmute`; `ToggleMute` is not a substitute. These send General commands. | Can send `VolumeUp`, `VolumeDown`, `Mute`, `Unmute`, or `ToggleMute` if the client accepts them. Cannot pass an absolute volume. |
| Repeat and shuffle | Not controlled by the Emby integration. | `repeat_set` uses `SetRepeatMode`. `shuffle_set` requires `SetShuffleQueue` and sends it as advertised; `SetShuffle` alone is not equivalent. These use the General command endpoint, `POST /Sessions/{id}/Command`. | No repeat or shuffle payload support. |
| Queue | Browser playback does not expose the Emby device queue. | `queue_size` is read-only and present when Emby reports a nonempty queue. `queue_position` is one-based and omitted unless the current item matches exactly one queue entry. No queue-clear action is supported. | No queue attributes or clear action. |
| Input, audio and subtitle selection | Optional **Audio & subtitles** folder for explicit choices before playing a video. No in-player track switching or Emby session track control. | No `select_source` action or audio/subtitle track selector. Audio/video codec, layout and title attributes describe reported media, not selectable tracks. | `SetAudioStreamIndex` and `SetSubtitleStreamIndex` need arguments, which this entity cannot send. |
| State and diagnostics | A browser stream is not feedback for a native Emby entity. | State (idle, playing, paused), playback position, volume, mute, repeat and shuffle reflect session data when available. A command response alone does not confirm the resulting state. See [Download Diagnostics](TROUBLESHOOTING.md#download-diagnostics) for available snapshots. | No playback state feedback from a command. Use the associated `media_player` state. |

For a real Emby device, check its HA `supported_features` in **Developer Tools → States**. A client can accept a command without providing the corresponding state field. The compatibility rules above do not assert that each device accepts every dispatched command.

### Choose audio and subtitles before browser playback

In HA's Media browser, select the Emby server and open **Audio & subtitles**. Open a video library, choose a movie or episode, choose a version if offered, and choose the audio track. Finally, choose **Play without subtitles** or **Play with … subtitles**. Only supported embedded SRT/SubRip subtitles appear. Named tracks and versions come from Emby; identical names are numbered to distinguish them. Use HA's **List** view to read longer labels and navigate the choices with the keyboard (Tab, arrow keys, Enter).

This optional path requests an H.264/AAC conversion with the chosen audio track and, if selected, subtitles burned into the picture. It can require more server resources than direct playback. Neither the audio track nor the burned-in subtitles can be changed while the video is playing; return to the browser to choose again. If a choice is no longer available, return to the video and refresh the choices. Your ordinary Movies and TV Shows paths still use your existing playback settings and server defaults, with no additional selection steps. This feature does not send commands to remote Emby devices.

### Seeking within browser playback

In HA's Media browser, choose **Web browser** as the playback target, then open a video through the ordinary Movies or TV Shows folders (including Decade), or through **Audio & subtitles** to select a track first. Click or drag the player's timeline to seek forward or backward. Compatible direct files continue to use ordinary HTTP byte-range playback; their original bytes are not converted.

For converted MP4 video on compatible Emby servers (4.9.1.90 or newer), the integration requests finite HLS video with H.264/AAC and short segments instead of a single progressive MP4 stream. This allows the browser to request new segments when seeking outside the buffered portion, and applies to explicit audio/subtitle selections too. A seek can take time while the server transcodes the requested part. Configured bitrate limits still apply; with neither limit set, HLS requests 4 Mbps video and 128 kbps audio.

HLS is limited to browser-targeted playback with a configured Emby browsing profile, known source and playback session, and a known positive duration up to 12 hours. Older or unknown server versions, unavailable negotiation details, other configured containers (ordinary playback), or other playback targets retain the existing stream route. A converted progressive MP4 may display the total duration without supporting arbitrary seeking; the integration does not simulate byte-range support. This change does not add live track switching in the native player or seek controls on remote Emby sessions.

---

## Remote Entity Services

Each Emby client creates a remote entity for navigation commands.

### remote.send_command

Send argument-free General commands to Emby clients. The client determines which commands it accepts. `num_repeats` and `delay_secs` affect local dispatch only. No command arguments are forwarded, so `SetVolume`, `SetAudioStreamIndex`, `SetSubtitleStreamIndex`, and `SendString` are not supported through this action. Use `media_player.volume_set` to set an absolute volume on a compatible player.

```yaml
service: remote.send_command
target:
  entity_id: remote.living_room_tv_remote
data:
  command: Select
```

**Example commands (client support varies):**

| Command | Description |
|---------|-------------|
| `MoveUp` | Navigate up |
| `MoveDown` | Navigate down |
| `MoveLeft` | Navigate left |
| `MoveRight` | Navigate right |
| `PageUp` | Page up in lists |
| `PageDown` | Page down in lists |
| `Select` | Select/confirm current item |
| `Back` | Go back |
| `GoHome` | Go to home screen |
| `GoToSettings` | Open settings |
| `ToggleContextMenu` | Open context menu |
| `ToggleOsdMenu` | Toggle on-screen display |
| `VolumeUp` | Increase volume |
| `VolumeDown` | Decrease volume |
| `Mute` | Mute audio |
| `Unmute` | Unmute audio |
| `ToggleMute` | Toggle mute state |

**Send Multiple Commands:**

```yaml
service: remote.send_command
target:
  entity_id: remote.living_room_tv_remote
data:
  command:
    - MoveDown
    - MoveDown
    - Select
```

### remote.turn_on / turn_off

These are not supported - Emby remotes are virtual entities.

---

## Notify Entity Services

Each Emby client creates a notify entity for on-screen messages.

### notify.send_message

Display a message on the Emby client screen.

```yaml
service: notify.send_message
target:
  entity_id: notify.living_room_tv_notification
data:
  message: "Dinner is ready!"
  title: "Kitchen"  # Optional
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `message` | Yes | Message text to display |
| `title` | No | Message header/title |

The message will display for approximately 5 seconds on the Emby client.

---

## Button Entity Services

### button.press

Press a button entity to trigger server actions.

```yaml
service: button.press
target:
  entity_id: button.emby_server_refresh_library
```

**Available Buttons:**

| Button | Description |
|--------|-------------|
| `button.emby_server_refresh_library` | Trigger a full library scan |

---

## Custom Emby Services

These are custom services specific to the Emby integration.

### embymedia.send_message

Send a message to one or more Emby clients with more options than the notify entity.

```yaml
service: embymedia.send_message
target:
  entity_id: media_player.living_room_tv
data:
  message: "Important notification!"
  header: "Alert"        # Optional, message header
  timeout_ms: 10000      # Optional, display time in milliseconds (default: 5000)
```

**Parameters:**

| Parameter | Required | Default | Description |
|-----------|----------|---------|-------------|
| `message` | Yes | — | Message text |
| `header` | No | "" | Message header |
| `timeout_ms` | No | 5000 | Display duration (1000-60000 ms) |

### embymedia.send_command

Send a general command to Emby clients.

```yaml
service: embymedia.send_command
target:
  entity_id: media_player.living_room_tv
data:
  command: GoHome
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `command` | Yes | Command name (see remote commands above) |

### embymedia.mark_played

Mark an item as played/watched.

```yaml
service: embymedia.mark_played
target:
  entity_id: media_player.living_room_tv
data:
  item_id: "abc123"      # Emby item ID
  user_id: "xyz789"      # Omit to use the configured Emby browsing profile
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `item_id` | Yes | Emby item ID to mark as played |
| `user_id` | If no profile is configured | Emby user ID; defaults to the server entry's browsing profile, never the session user |

### embymedia.mark_unplayed

Mark an item as unplayed/unwatched.

```yaml
service: embymedia.mark_unplayed
target:
  entity_id: media_player.living_room_tv
data:
  item_id: "abc123"
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `item_id` | Yes | Emby item ID to mark as unplayed |
| `user_id` | If no profile is configured | Emby user ID; defaults to the server entry's browsing profile, never the session user |

### embymedia.add_favorite

Add an item to user's favorites.

```yaml
service: embymedia.add_favorite
target:
  entity_id: media_player.living_room_tv
data:
  item_id: "abc123"
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `item_id` | Yes | Emby item ID to add to favorites |
| `user_id` | If no profile is configured | Emby user ID; defaults to the server entry's browsing profile, never the session user |

### embymedia.remove_favorite

Remove an item from user's favorites.

```yaml
service: embymedia.remove_favorite
target:
  entity_id: media_player.living_room_tv
data:
  item_id: "abc123"
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `item_id` | Yes | Emby item ID to remove from favorites |
| `user_id` | If no profile is configured | Emby user ID; defaults to the server entry's browsing profile, never the session user |

### embymedia.refresh_library

Trigger a library scan on the Emby server.

```yaml
service: embymedia.refresh_library
target:
  entity_id: media_player.living_room_tv
data:
  library_id: "abc123"   # Optional, refreshes all if not specified
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `library_id` | No | Specific library to refresh (all if omitted) |

### embymedia.play_instant_mix

Play an instant mix (similar music) based on a song, album, or artist.

```yaml
service: embymedia.play_instant_mix
target:
  entity_id: media_player.living_room_tv
data:
  item_id: "abc123"      # Emby item ID (song, album, or artist)
  user_id: "xyz789"      # Omit to use the configured Emby browsing profile
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `item_id` | Yes | Emby item ID to use as seed for instant mix |
| `user_id` | If no profile is configured | Emby user ID; defaults to the server entry's browsing profile, never the session user |

**Example - Play music similar to current song:**

```yaml
automation:
  - alias: "Instant Mix from Now Playing"
    trigger:
      - platform: event
        event_type: mobile_app_notification_action
        event_data:
          action: instant_mix
    action:
      - service: embymedia.play_instant_mix
        target:
          entity_id: media_player.living_room_tv
        data:
          item_id: "{{ state_attr('media_player.living_room_tv', 'media_content_id') }}"
```

### embymedia.play_similar

Play similar items based on a media item (works for movies, TV shows, or music).

This action fetches recommendations on demand for playback. The `similar_items` entity cache has no automatic refresh in normal operation, so do not rely on a `similar_items` state attribute in cards or automations.

```yaml
service: embymedia.play_similar
target:
  entity_id: media_player.living_room_tv
data:
  item_id: "abc123"      # Emby item ID
  user_id: "xyz789"      # Omit to use the configured Emby browsing profile
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `item_id` | Yes | Emby item ID to find similar items for |
| `user_id` | If no profile is configured | Emby user ID; defaults to the server entry's browsing profile, never the session user |

**Example - Play movies similar to last watched:**

```yaml
script:
  play_similar_movies:
    alias: "Play Similar Movies"
    sequence:
      - service: embymedia.play_similar
        target:
          entity_id: media_player.living_room_tv
        data:
          item_id: "{{ movie_id }}"
```

### embymedia.clear_queue

This legacy service sends Stop to an Emby client. **It does not clear the queue.** Use `media_player.media_stop` for new automations. The legacy behavior is tracked in #425.

```yaml
service: embymedia.clear_queue
target:
  entity_id: media_player.living_room_tv
```

### embymedia.create_playlist

Create a new playlist on the Emby server.

```yaml
service: embymedia.create_playlist
target:
  entity_id: media_player.living_room_tv
data:
  name: "Road Trip Mix"
  media_type: "Audio"     # "Audio" or "Video"
  user_id: "xyz789"       # Required
  item_ids:               # Optional - initial items to add
    - "abc123"
    - "def456"
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `name` | Yes | Name for the new playlist |
| `media_type` | Yes | "Audio" or "Video" (playlists can't mix types) |
| `user_id` | Yes | User ID who will own the playlist |
| `item_ids` | No | List of item IDs to add initially |

### embymedia.add_to_playlist

Add items to an existing playlist.

```yaml
service: embymedia.add_to_playlist
target:
  entity_id: media_player.living_room_tv
data:
  playlist_id: "playlist123"
  item_ids:
    - "ghi789"
    - "jkl012"
  user_id: "xyz789"       # Required
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `playlist_id` | Yes | Emby playlist ID |
| `item_ids` | Yes | List of item IDs to add |
| `user_id` | Yes | User ID (for permission validation) |

### embymedia.remove_from_playlist

Remove items from a playlist.

> **Important:** Use `PlaylistItemId` values (not media item IDs). Get these from the playlist sensor attributes or by browsing the playlist.

```yaml
service: embymedia.remove_from_playlist
target:
  entity_id: media_player.living_room_tv
data:
  playlist_id: "playlist123"
  playlist_item_ids:
    - "1"    # PlaylistItemId, NOT the media item ID
    - "2"
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `playlist_id` | Yes | Emby playlist ID |
| `playlist_item_ids` | Yes | List of PlaylistItemId values (from playlist items) |

**Example - Add currently playing song to a playlist:**

```yaml
automation:
  - alias: "Add to Favorites Playlist"
    trigger:
      - platform: event
        event_type: mobile_app_notification_action
        event_data:
          action: add_to_playlist
    action:
      - service: embymedia.add_to_playlist
        target:
          entity_id: media_player.living_room_tv
        data:
          playlist_id: "my_favorites_playlist_id"
          item_ids:
            - "{{ state_attr('media_player.living_room_tv', 'media_content_id') }}"
          user_id: "{{ user_id }}"
```

---

## Service Targeting

### By Entity ID

Target one or more entities directly:

```yaml
service: embymedia.send_message
target:
  entity_id:
    - media_player.living_room_tv
    - media_player.bedroom_tv
data:
  message: "Hello!"
```

### By Device ID

Target by device ID (from Developer Tools):

```yaml
service: embymedia.send_message
target:
  device_id: "abc123def456"
data:
  message: "Hello!"
```

### By Area

Target all Emby entities in an area:

```yaml
service: media_player.media_pause
target:
  area_id: living_room
```

### Multiple Targets

Combine multiple targeting methods:

```yaml
service: embymedia.send_message
target:
  entity_id: media_player.kitchen_tv
  area_id: bedroom
  device_id: "abc123"
data:
  message: "Movie night!"
```

---

## Finding Item IDs

To use services like `mark_played` or `add_favorite`, you need the Emby item ID.

### From Entity Attributes

When something is playing, check the entity attributes:

1. Go to **Developer Tools** → **States**
2. Find your media player entity
3. Look for `media_content_id` attribute

### From Emby URL

When viewing an item in Emby's web interface:
- URL format: `http://emby:8096/web/index.html#!/item?id=abc123`
- The item ID is the `id` parameter: `abc123`

### From Media Browser

The media browser content IDs are in the format required by services.

---

## Examples

### Complete Movie Night Automation

```yaml
automation:
  - alias: "Movie Night Setup"
    trigger:
      - platform: state
        entity_id: input_boolean.movie_night
        to: "on"
    action:
      # Dim the lights
      - service: light.turn_on
        target:
          entity_id: light.living_room
        data:
          brightness_pct: 5
      # Send notification to all TVs
      - service: embymedia.send_message
        target:
          entity_id:
            - media_player.living_room_tv
            - media_player.bedroom_tv
        data:
          message: "Movie night is starting!"
          header: "🎬 Movie Night"
          timeout_ms: 8000
      # Start playing from queue
      - service: media_player.media_play
        target:
          entity_id: media_player.living_room_tv
```

### Mark Series as Watched

```yaml
script:
  mark_series_watched:
    alias: "Mark Series as Watched"
    sequence:
      - service: embymedia.mark_played
        target:
          entity_id: media_player.living_room_tv
        data:
          item_id: "{{ series_id }}"
```

---

## Limitations

### TTS Announcements (MEDIA_ANNOUNCE) Not Supported

The Emby integration **does not support** the `announce` parameter for TTS (text-to-speech) announcements. This is due to a fundamental limitation in the Emby API:

- **Emby can only play library items** - The Play command (`/Sessions/{Id}/Playing`) requires `ItemIds` referencing items in the Emby media library
- **No URL playback** - There is no API endpoint to play arbitrary URLs on Emby clients
- **TTS requires URLs** - Home Assistant's TTS system generates audio URLs (`media-source://tts/...`) that cannot be played through Emby

**Workaround:** Use the `embymedia.send_message` or `notify.send_message` services to display text on screen instead of playing audio announcements.

For more details, see the [archived Phase 14 notes](archive/phases/phase-14-tasks.md#task-7-announcement-support-media_announce).

---

## Next Steps

- **[Automations](AUTOMATIONS.md)** - Ready-to-use automation examples
- **[Configuration](CONFIGURATION.md)** - Integration settings
- **[Troubleshooting](TROUBLESHOOTING.md)** - Fix common issues
