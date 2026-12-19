# Configuration Reference

Everything you need to connect and customize your Emby Media integration.

Not sure which options you need? See the [User Guide](USER_GUIDE.md) for examples.

---

## Quick Setup

### 1. Get Your API Key

1. Open Emby Server Dashboard: `http://your-server:8096`
2. **Settings** (⚙️) → **Advanced** → **API Keys**
3. Click **+ New API Key**
4. Name it "Home Assistant" → **OK**
5. **Copy the key** — you'll need it next

> 💡 **Tip:** Store your API key securely. Anyone with this key can control your Emby server.

### 2. Add the Integration

1. **Settings** → **Devices & Services**
2. Click **+ Add Integration**
3. Search for **"Emby Media"**
4. Enter your connection details (see table below)
5. Click **Submit**

---

## Connection Settings

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| **Host** | ✓ | — | Emby server hostname or IP address |
| **Port** | ✓ | 8096 | Server port number |
| **Use SSL** | | false | Enable for HTTPS connections |
| **API Key** | ✓ | — | API key from Emby dashboard |
| **Verify SSL Certificate** | | true | Verify the certificate and server identity for HTTPS |

### Connection Examples

<table>
<tr>
<td width="33%">

**Local HTTP**
```
Host: 192.168.1.100
Port: 8096
Use SSL: ☐
```

</td>
<td width="33%">

**Local HTTPS (trusted certificate)**
```
Host: emby.local
Port: 8920
Use SSL: ☑
Verify SSL Certificate: ☑
```

</td>
<td width="33%">

**Remote with SSL**
```
Host: emby.example.com
Port: 443
Use SSL: ☑
Verify SSL Certificate: ☑
```

</td>
</tr>
</table>

### TLS trust

For HTTPS, keep verification enabled. Use the hostname on the certificate and
serve the full certificate chain from Emby or your reverse proxy. The issuer
must be trusted by the environment running Home Assistant, not just by your
browser. For a private CA, use your installation's supported trust-store
procedure, or use a certificate Home Assistant already trusts. Use plain HTTP
only on a trusted private network; it does not encrypt the API key or traffic.

Turning off **Verify SSL Certificate** (**Verify TLS certificate** in
Reconfigure) keeps encryption but does not verify the server's identity. An
interceptor could obtain the API key or alter the response. Do not use this on
an untrusted network or rely on it for artwork visibility enforcement. See
[certificate troubleshooting](TROUBLESHOOTING.md#ssl-certificate-verification-failed).

### Recover an existing connection

Go to **Settings → Devices & services → Emby Media**, open the server entry's
three-dot menu, and select **Reconfigure**. Update the address or API key, then
choose an Emby browsing profile (or **No browsing profile** to keep library
browsing off). This updates the existing entry for the **same Emby server** and
keeps its devices, entities and other options. If Home Assistant cannot verify
the original server identity, it will not replace the entry; add a different
server as a separate integration entry.

Use the final Emby API endpoint directly. Enter only the hostname or IP in
**Host** (for IPv6, use brackets, such as `[2001:db8::1]`); set the port and
HTTPS separately. For example, if a reverse proxy redirects HTTP to HTTPS,
enter its HTTPS hostname and port (often `443`) and enable **Use HTTPS**. Enter
the API key again when changing the host, port or HTTPS setting, or when turning
off certificate verification for HTTPS.

The integration does not follow HTTP redirects for Emby API or artwork
requests, so it cannot forward the Emby API key to an unintended destination.
If a proxy redirects individual API or artwork paths, configure it to serve or
proxy those paths directly without a redirect.

---

## Options (Post-Setup)

Change these anytime: **Settings** → **Devices & Services** → **Emby Media** → **Configure**

### Update Settings

| Option | Default | Range | Description |
|--------|---------|-------|-------------|
| **Scan Interval** | 10 | 5-300s | How often to poll for session updates |
| **Enable WebSocket** | ✓ | — | Real-time updates (recommended) |
| **WebSocket Interval** | 1500 | 500-10000ms | Session subscription rate |
| **Library Scan Interval** | 1 hour | 1-24h | How often to update library counts |
| **Server Scan Interval** | 5 min | 5m-1h | How often to check server status |

**About Scan Interval:**
- Lower = more responsive, more server load
- This is the normal polling frequency when WebSocket is disabled or session updates are not healthy.
- Once the socket delivers consecutive fresh session snapshots, it replaces regular session polling. Polling resumes if those updates stop.

**About Library Scan Interval:**
- Controls how often library statistics (movie count, etc.) are updated
- Lower values increase server load with minimal benefit
- A healthy WebSocket extends periodic library polling; a disconnect restores the configured interval. Library change events can trigger refreshes between polls.

**About Server Scan Interval:**
- Controls how often server status (version, tasks) is checked
- 5 minutes is sufficient for most use cases
- Increase to 1 hour for low-power servers

**About WebSocket:**
- Near-instant state updates
- Auto-reconnects if disconnected
- Falls back to polling if unavailable
- **Recommended:** Keep enabled

> For detailed efficiency information, see **[Efficiency Best Practices](EFFICIENCY.md)**

### Device Filtering

| Option | Default | Description |
|--------|---------|-------------|
| **Ignored Devices** | — | Comma-separated list of device names to hide |
| **Ignore Web Players** | ✗ | Hide all browser-based sessions |

**Example:**
```
Guest iPad, Kids Tablet, Web Player
```

### Entity Naming

| Option | Default | Description |
|--------|---------|-------------|
| **Prefix Media Players** | ✓ | Add "Emby" prefix to media player names |
| **Prefix Remote** | ✓ | Add "Emby" prefix to remote entity names |
| **Prefix Notify** | ✓ | Add "Emby" prefix to notify entity names |
| **Prefix Button** | ✓ | Add "Emby" prefix to button entity names |

**With prefix ON:** `media_player.emby_living_room_tv`
**With prefix OFF:** `media_player.living_room_tv`

These are examples of generated IDs, not a promise that an existing ID will be
renamed. To rename an existing entity safely, use [its Home Assistant entity settings](TROUBLESHOOTING.md#entity-names-are-strange).

### Transcoding Options

| Option | Default | Description |
|--------|---------|-------------|
| **Direct Play** | ✓ | Try direct play before transcoding |
| **Video Container** | mp4 | Container format: mp4, mkv, webm |
| **Max Video Bitrate** | — | Limit video bitrate (kbps) |
| **Max Audio Bitrate** | — | Limit audio bitrate (kbps) |

**How playback is negotiated (issue #345):**

For each video, Home Assistant asks Emby's PlaybackInfo which source can play with
your settings, then requests the stream to match:

| Direct Play | Item can direct play within the Max Video Bitrate | Request | Returned MIME |
|-------------|---------------------------------------------------|---------|---------------|
| on | yes | Direct stream of the original file (`Static=true`); the Video Container setting does not change the file | the source file's container: `video/mp4` for mp4, `video/x-matroska` for mkv, `video/webm` for webm |
| on | no (or too high a bitrate) | Transcode to the Video Container, capped at Max Video Bitrate (`Static=false`, `MaxStreamingBitrate`) | `video/mp4`, `video/x-matroska` (mkv) or `video/webm` for the chosen container |
| off | — | Always transcode to the Video Container, capped at Max Video Bitrate | as above |

If Emby reports a source container that is not mp4, mkv or webm (for example avi or ts), the returned MIME falls back to `video/mp4` and a warning naming the item is logged. If the source reports no container, the configured Video Container is used.

If no source can be played with these settings, playback fails with an error that names
the item (for example "Unsupported media ... transcoding is not available for it"). Change
Direct Play, the Max Video Bitrate, or the Video Container, or check the item on the server.

The Max Audio Bitrate is sent as `MaxAudioBitRate` for audio tracks only.
Playing audio from Emby Media Source through Home Assistant requires an enabled
Emby browsing profile selected for that server. This applies even when Emby has
no active playback or controllable players, because its universal audio endpoint
requires a user. If no profile is selected, or it has been removed or disabled,
open Settings → Devices & services → Emby Media, then use the server entry's
Reconfigure option to choose an available profile. The integration verifies the
selected profile before generating the stream URL and never substitutes another
session's user or switches to a static audio stream that ignores negotiation.

**Emby player audio attributes:** `audio_codec`, `audio_channel_layout` and
`audio_display_title` describe the selected **source audio track** in the current
Emby session. The integration matches `PlayState.AudioStreamIndex` (including
zero) to an audio stream's `Index`, not to its position in the stream list.
If the index is absent, invalid or does not match an audio stream, the first
audio stream is used as a compatibility fallback; unavailable fields are
omitted. A track change within the same item updates these attributes from
session updates without additional requests. They do not describe the
transcoded output format or the codec/layout actually delivered to or decoded
by the playback device.

**Client support:** These settings are sent to Emby through Home Assistant's stream proxy, so
they apply to any Home Assistant media player that plays the returned stream. Some clients
ignore a container or bitrate hint, and some cannot play `mkv` or `webm` at all. Direct Play
depends on the client's codec support; if a client cannot play the original file, choose a
lower bitrate or the `mp4` container. Settings that apply only to some clients are noted
in the table above.

**Video Container:**
- `mp4` — Most compatible, works everywhere
- `mkv` — Better quality, less compatible
- `webm` — Web-optimized, limited support

**Bitrate Guidelines:**

| Quality | Video (kbps) | Audio (kbps) |
|---------|-------------|--------------|
| 1080p High | 10000-15000 | 320 |
| 1080p Medium | 6000-8000 | 256 |
| 720p | 4000-5000 | 192 |
| Mobile | 2000-3000 | 128 |

---

## YAML Configuration (Optional)

Use the UI for normal setup. You can also import connection settings from YAML or use YAML to configure an artwork access policy for an existing server.

> **Note:** YAML imports connection settings only. Advanced options (device filtering, transcoding, entity prefixes) must be configured through **Settings** → **Devices & Services** → **Emby Media** → **Configure** after setup.

### Basic YAML Setup

**configuration.yaml:**
```yaml
embymedia:
  host: emby.local
  api_key: !secret emby_api_key
  port: 8096        # Optional, default: 8096
  ssl: false        # Optional, default: false
  verify_ssl: true  # Optional, default: true
```

**secrets.yaml:**
```yaml
emby_api_key: your-api-key-here
```

After restarting Home Assistant, the YAML configuration is imported as a config entry. You can then modify advanced options through the UI.

### Artwork Access by Home Assistant User

See [Who should see this poster?](USER_GUIDE.md#who-should-see-this-poster) before choosing a policy. Configure this policy in Options or YAML; it is separate from the entry's browsing profile.

**Native configuration (recommended):** As a Home Assistant administrator, open **Settings → Devices & services → Emby Media → Configure → Artwork access** on the desired server. Enable the policy and review the two independent allowances, both enabled by default. Then add, edit or remove mappings using the named active Home Assistant users and Emby profiles. Multiple Home Assistant users can use the same Emby profile. A missing or disabled account is marked with a dash; a directory lookup failure is reported separately and does not remove saved restrictions. Removing a mapping or changing defaults may widen access; review the confirmation before saving. To temporarily stop enforcing the policy, disable it; re-enabling retains the existing mappings and both allowances. An active policy with no mappings is valid. For strict access, switch **both** allowances off and add the required verified mappings.

Saving a change in Artwork access automatically reloads that Emby Media entry; no Home Assistant restart is needed for changes made in Options.

**YAML alternative:** YAML remains authoritative for each server with an explicit YAML policy. The Artwork access screen shows the effective policy and its server ID but offers no policy editing. YAML never overwrites previously stored native settings. If you remove this server's YAML policy and restart Home Assistant, its earlier native policy (including its enabled/disabled state) resumes; if none was saved, the existing HA-authenticated compatibility behavior resumes. Review this before removing YAML.

**Migrating an existing YAML policy to Options:** There is no automatic migration. Keep a private copy of the YAML policy, including its allowances and mappings. Plan the change during a maintenance window when other viewers cannot access artwork: after removing the YAML policy and restarting, configure and enable the native policy, restore the equivalent permissions and mappings, and verify them before restoring viewer access. For strict access, turn both allowances off when enabling, before adding mappings. If migration is unsuccessful, restore the saved YAML policy and restart. You can continue using YAML indefinitely instead.

Use `artwork_access` to control access to images served by the Emby Media integration's artwork proxy. Each policy is keyed by the **Emby server ID**; the `profiles` mapping pairs **Home Assistant user IDs** with **Emby user profile IDs** on that server.

```yaml
embymedia:
  artwork_access:
    "YOUR_EMBY_SERVER_ID":
      allow_unmapped_users: false
      allow_shared_urls: false
      profiles:
        "HA_USER_ID": "EMBY_PROFILE_ID"
```

For a server added through the Home Assistant UI, use this block by itself. If you use legacy YAML connection settings, add `artwork_access` alongside `host` and `api_key` under the existing `embymedia` key. The policy stays in YAML and is not imported into the config entry. Check the configuration and **restart Home Assistant** after changes; reloading the entry does not reread YAML. Invalid policy settings prevent the integration from loading rather than silently falling back to unrestricted compatibility behavior.

| Setting | Default | What it controls |
|---------|---------|------------------|
| `profiles` | `{}` | An authenticated request from a mapped Home Assistant user is allowed only if Emby confirms the item is visible to the matching enabled Emby profile. There is no fallback if visibility cannot be confirmed. |
| `allow_unmapped_users` | `true` | An authenticated Home Assistant user without a mapping can get artwork without a per-profile Emby visibility check. Set to `false` to require mappings for these requests. |
| `allow_shared_urls` | `true` | Valid Home Assistant signed image URLs without separate viewer authentication may display artwork without a per-profile check. The signature authenticates the URL, not the viewer. Set to `false` to deny such requests, even when the URL signer has a mapping. Dashboard artwork that uses these URLs will be missing. |

For mapped viewers, the proxy checks the enabled profile and searches its Emby library for the exact item ID and type on every artwork request. Supported types are `MusicAlbum`, `MusicArtist`, `BoxSet`, `Movie`, `Episode`, `Series`, `Season`, `MusicVideo`, `Audio`, `Video`, `Photo`, `PhotoAlbum`, `Book`, `AudioBook`, and `Trailer`. Unsupported types (including `Playlist`), missing item names, names longer than 512 characters, or items not found among the first 50 search results are denied. An Emby error or timeout also denies the request. This can cause missing artwork even for a permitted item; there is no unrestricted fallback for mapped viewers.

Servers without a matching policy keep the existing Home Assistant-authenticated artwork behavior. Check the Home Assistant startup log for policy keys that do not match an Emby server ID. For a restricted library, set **both** flags to `false`, map each authorized user to a least-privilege Emby profile, and verify the results with those users. Use HTTPS with trusted server certificates and certificate verification enabled to rely on Emby profile authorization. The explicit `verify_ssl: false` option also disables certificate verification for configured artwork requests; accepting an untrusted or self-signed certificate this way can expose credentials and invalidate the visibility checks if the connection is intercepted. These settings affect only images served through this integration's proxy. They do not change Emby permissions, direct Emby access, video streams, media browsing, or which metadata Home Assistant entities expose.

**Finding IDs:**

- **Emby server ID:** Open the server's **Configure → Artwork access** screen in Home Assistant and copy the displayed server ID. Starting in v0.16.0, diagnostics no longer supply `server_info.server_id`. Existing YAML policy keys do not change. Keep server IDs and credentials private; never put an API key in a URL or share the response or key.
- **Home Assistant user ID:** In **Settings → People**, identify the person linked to the login. In **Developer Tools → States**, find that person's `person.*` entity and copy its `user_id` attribute. Do not use the entity ID or display name.
- **Emby profile ID:** In your Emby server's admin dashboard, open **Users** and select the local user. Copy only the user ID from the user-edit page's address if shown. Alternatively, use your server's authenticated Emby API `GET /Users` and read the matching user's `Id`; keep authentication in an `X-Emby-Token` header, not in the URL. Never share API keys, tokens, complete diagnostic files, or full signed image URLs.

Copy IDs exactly, including case. The YAML accepts strings of 1–128 ASCII letters, digits, underscores, or hyphens. Quoting IDs prevents numeric-looking ones from being read as numbers.

---

## Multiple Emby Servers

Add the integration multiple times for multiple servers:

1. **Settings** → **Devices & Services** → **+ Add Integration**
2. Search **"Emby Media"**
3. Enter second server's details

Each server creates its own set of entities.

---

## User Selection

The browsing profile belongs to the Emby server entry, not to the Home Assistant viewer. It determines which libraries appear in Media and which items appear in an Emby player's browse and search results. If the profile is missing or disabled, use [Reconfigure](#recover-an-existing-connection) to choose an available one. **No browsing profile** leaves library browsing off. The integration does not borrow the user of an active player.

To limit which libraries appear, create or select a non-admin Emby user whose
**Library Access** in Emby includes only those libraries. Select that profile
in the Home Assistant entry. The integration does not have its own per-library
selection list. This does not narrow the server API key's permissions or
create per-viewer access control in Home Assistant. If discovery is enabled
and no profile is selected, discovery entities can cover all Emby users even
though browsing is off.

- **Media Source:** Universal audio requires a verified, enabled profile. For video, Media Source uses the configured ID for playback negotiation and the stream when set; without it, a direct item request may still use the API key without profile restrictions. Do not treat **No browsing profile** as an access control.
- **Emby player:** Encoded Media Source selections, container expansion and explicit series resume need an enabled browsing profile on that server entry. Ordinary playback with a valid literal Emby item ID can still work with only an API key.
- **Actions:** For actions such as `embymedia.mark_played`, an explicit `user_id` overrides the configured profile. Without either identity, the action fails; it does not use the active session user. See the [Services reference](SERVICES.md#embymediamark_played).
- **Artwork:** To restrict proxy images separately by Home Assistant user, see [Artwork Access by Home Assistant User](#artwork-access-by-home-assistant-user).

---

## Troubleshooting Configuration

### "Connection Failed"

1. ✓ Verify Emby is running: `http://your-server:8096`
2. ✓ Check firewall allows the port
3. ✓ Check that Home Assistant resolves the hostname and can reach the final API endpoint
4. ✓ For HTTPS, check [TLS trust](#tls-trust) rather than disabling verification

### "Invalid API Key"

1. ✓ Generate a **new** key in Emby Dashboard
2. ✓ Check for extra spaces when pasting
3. ✓ Verify key hasn't been revoked

### "No Devices Found"

1. ✓ Open Emby on at least one client device
2. ✓ Ensure device supports remote control
3. ✓ Check device isn't in "Ignored Devices" list

### Changes Not Taking Effect

- UI changes apply immediately
- YAML changes require Home Assistant restart
- Reload integration: **Emby Media** → ⋮ → **Reload**

---

## Next Steps

- **[Services](SERVICES.md)** — Available service calls
- **[Automations](AUTOMATIONS.md)** — Ready-to-use automation examples
- **[Troubleshooting](TROUBLESHOOTING.md)** — Detailed problem solving
