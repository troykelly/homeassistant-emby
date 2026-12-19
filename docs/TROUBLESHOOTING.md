# Troubleshooting Guide

This guide helps you resolve common issues with the Emby Media integration.

## Table of Contents

- [Connection Issues](#connection-issues)
- [Authentication Issues](#authentication-issues)
- [Entity Issues](#entity-issues)
- [Playback Issues](#playback-issues)
- [WebSocket Issues](#websocket-issues)
- [Media Browsing Issues](#media-browsing-issues)
- [Performance Issues](#performance-issues)
- [Getting Diagnostics](#getting-diagnostics)
- [Reporting Issues](#reporting-issues)

---

## Connection Issues

### "Connection Failed" During Setup

**Symptoms:**
- Error message "Cannot connect to Emby server"
- Timeout during configuration

**Solutions:**

1. **Verify Emby is running:**
   - Open `http://your-server:8096` in a browser
   - You should see the Emby web interface

2. **Check the host and port:**
   - Check that Home Assistant resolves the configured hostname. For HTTPS, use the hostname on the certificate.
   - Default ports: `8096` (HTTP), `8920` (HTTPS)

3. **Check firewall:**
   - Ensure your firewall allows connections on the Emby port
   - Permit traffic from Home Assistant to the Emby endpoint; don't expose the Emby port to the internet for this test.

4. **Check network connectivity:**
   - From Home Assistant's network, check the configured endpoint. For example, a local HTTP server should return JSON from `curl --fail http://your-emby-server:8096/System/Info/Public` (no API key needed).
   - Use the corresponding HTTPS endpoint for a TLS connection; a redirect is not enough. Enter the final API endpoint in [Reconfigure](CONFIGURATION.md#recover-an-existing-connection).

5. **For Docker users:**
   - Ensure HA container can reach Emby container
   - Use the Docker network IP or container name if on the same network

### "SSL Certificate Verification Failed"

**Symptoms:**
- Error during HTTPS connection
- Works in browser but not in HA

**Solutions:**

1. Check the certificate validity dates and use the hostname listed on it.
2. Make sure Emby or the reverse proxy serves the full certificate chain.
3. The Home Assistant runtime must trust the issuer. A browser's trust settings do not carry over. For a private CA, follow the [TLS trust guidance](CONFIGURATION.md#tls-trust) for your Home Assistant installation.

Keep certificate verification enabled. Disabling it lets an interceptor impersonate Emby, even on a local network.

For install or update problems, see [Marketplace update troubleshooting](INSTALLATION.md#marketplace-does-not-show-a-new-update) or [repair and reinstall](INSTALLATION.md#repair-or-reinstall-without-editing-storage).

---

## Authentication Issues

### "Invalid API Key"

**Symptoms:**
- Authentication error during setup
- Previously working integration stops working

**Solutions:**

1. **Generate a new API key:**
   - Emby Dashboard → Settings → Advanced → API Keys
   - Create a new key. For an existing entry, enter it through [Reconfigure](CONFIGURATION.md#recover-an-existing-connection).

2. **Check for whitespace:**
   - Ensure no leading/trailing spaces when pasting the key
   - Copy the key directly from Emby, don't retype it

3. **Verify key hasn't been revoked:**
   - Check the API Keys page in Emby
   - Look for your key in the list

### "Access Denied" or "Unauthorized"

**Symptoms:**
- Setup succeeds but some features don't work
- Library browsing shows empty

**Solutions:**

1. **Check user permissions:**
   - If you selected a user during setup, that user's permissions apply
   - Ensure the user has access to the libraries you want to browse

2. **Verify library access:**
   - Emby Dashboard → Users → [Your User] → Library Access
   - Enable access to all required libraries

---

## Entity Issues

### No Entities Appearing

**Symptoms:**
- Integration shows as configured but no entities
- No media player entities visible

**Solutions:**

1. **Open Emby on a client device:**
   - Media players only appear when clients are connected
   - Open Emby on your TV, phone, or another device

2. **Check if device supports remote control:**
   - Not all Emby clients support remote control
   - Web browsers and official apps generally work

3. **Verify device isn't ignored:**
   - Check integration options for "Ignored Devices"
   - Remove the device from the ignored list if present

4. **Wait for the first poll:**
   - It can take up to the scan interval (default 10 seconds) for entities to appear

5. **Check Home Assistant logs:**
   - Look for errors related to `embymedia`
   - Go to Settings → System → Logs

### Entities Show as "Unavailable"

**Symptoms:**
- Media player shows unavailable
- Entity appears but can't be controlled

**Solutions:**

1. **Client disconnected:**
   - The Emby client may have closed
   - Reopen Emby on the device

2. **Session timeout:**
   - Long-idle sessions may be closed by Emby
   - Interact with Emby on the device to restore the session

3. **Server restart:**
   - After Emby server restart, clients need to reconnect
   - Wait a few minutes for sessions to re-establish

4. **Check coordinator status:**
   - The integration may have lost connection
   - Reload the integration: Settings → Devices & Services → Emby Media → ⋮ → Reload

### Entity Names Are Strange

**Symptoms:**
- Entity names don't match device names
- Multiple entities for same device

**Solutions:**

1. Open the entity's settings in Home Assistant. Change the display name first if the problem is only how it appears. A repeated name in an entity ID is not, by itself, an extra entity.
2. If you also change the **Entity ID**, check every dashboard, automation, script and template that references the old ID, and update those references as needed. The **Unique ID** is an internal identifier, not the editable entity ID.
3. If several entities actually exist, compare their server, device and availability before removing anything. Similar names can belong to distinct Emby clients or servers. Do not delete registry records or edit `.storage` to rename or deduplicate an entity.

---

## Playback Issues

### Playback Commands Don't Work

**Symptoms:**
- Play/Pause/Stop don't respond
- Volume changes don't apply

**Solutions:**

1. **Check client capabilities:**
   - Not all clients support all commands
   - Check `supported_features` attribute of the entity

2. **Verify active session:**
   - Commands only work on active sessions
   - Ensure Emby is open on the device

3. **Check API command:**
   - Some commands may not be supported by certain Emby versions
   - Try using the Emby web interface to verify functionality

### Seeking Doesn't Work

**Symptoms:**
- Seek bar moves but position doesn't change
- Position resets after seeking

**Solutions:**

1. **Client limitation:**
   - Some clients don't support remote seeking
   - Try a different client (web browser usually works)

2. **File format issue:**
   - Some file formats don't support seeking well
   - This is typically a client/transcoding issue

### Media Position Not Updating

**Symptoms:**
- Position stays at 0
- Position doesn't update during playback

**Solutions:**

1. **Enable WebSocket:**
   - Position updates more frequently with WebSocket
   - Enable in integration options

2. **Reduce scan interval:**
   - Set to 5 seconds for more frequent updates
   - Note: increases server load

### Now-Playing Artwork Is Blank or Incomplete

Capture the request from the affected Home Assistant page. An Emby web
interface screenshot or a successful `/Sessions` response does not show what
happened to that image request.

1. Enable [debug logging](#getting-debug-logs) for Emby Media.
2. Open the browser's developer tools on the affected Home Assistant page.
3. In **Network**, turn on **Preserve log** and reproduce the blank preview.
   Look for a request to `/api/media_player_proxy/` or `/api/embymedia/image/`.
   Record which route the browser used, or note that no matching request appeared.
4. Record the request time with its time zone, the HTTP status (or browser error),
   and the response `Content-Type` if present. For a non-image response, include
   a short, redacted error message or note that the body was empty. A `200`
   response alone does not establish that the browser received a complete image.
5. Include the integration, Home Assistant, and Emby Server versions. Include
   any Home Assistant log lines for that request time, such as
   `Error retrieving proxied image` or `custom_components.embymedia.image_proxy`
   messages. Note if neither appears.

Share only the relative path shape and query parameter names. Remove private
hosts, entity and item identifiers, query values, cookies, and credentials
(including `token`, `authSig`, and API keys) from all excerpts. Do not post
full request URLs, raw HAR files, or image bodies.

---

## WebSocket Issues

### WebSocket Won't Connect

**Symptoms:**
- Log shows WebSocket connection failures
- Real-time updates not working

**Solutions:**

1. **Check WebSocket URL:**
   - WebSocket uses `ws://` or `wss://` protocol
   - Ensure Emby's WebSocket is enabled

2. **Proxy interference:**
   - Reverse proxies may block WebSocket
   - Configure proxy to allow WebSocket connections
   - For nginx: add `proxy_http_version 1.1;` and `proxy_set_header Upgrade $http_upgrade;`

3. **Firewall issues:**
   - WebSocket uses the same port as HTTP
   - Ensure port is fully open (not just HTTP filtered)

### Frequent Disconnections

**Symptoms:**
- WebSocket connects but drops frequently
- States jump between values

**Solutions:**

1. **Network stability:**
   - Check for network issues between HA and Emby
   - Try wired connection instead of WiFi

2. **Server resources:**
   - Emby server may be overloaded
   - Check Emby server CPU/memory usage

3. **Disable WebSocket:**
   - If unstable, disable WebSocket in options
   - Polling will be used instead (slightly slower updates)

4. **Check reconnection:**
   - Integration automatically reconnects with exponential backoff
   - Check logs for reconnection attempts

---

## Media Browsing Issues

### Library Shows Empty

**Symptoms:**
- Browse Media shows no libraries
- Some libraries missing

**Solutions:**

1. **Missing or disabled profile:** In **Settings → Devices & services → Emby Media**, open the server entry menu and choose [Reconfigure](CONFIGURATION.md#recover-an-existing-connection). Choose an enabled named profile, not **No browsing profile**. An active client signed in to Emby does not supply one.
2. **Could not verify the profile:** Check the connection and retry the browse. This error does not establish that Emby deleted the profile.
3. **Folder opens but is empty:** Check **Emby Dashboard → Users → [User] → Library Access** for the selected profile. Clear the Home Assistant text filter and try the next page or another category. An empty folder is not a profile error.
4. **No active Emby player:** Open **Media → Emby → your server**. Browsing there does not need an active player.

### Media Won't Play from Browse

**Symptoms:**
- Can browse but "Play" does nothing
- Error when trying to play

**Solutions:**

1. **Check client capabilities:**
   - The selected client may not support the media type
   - Try a different client

2. **Transcoding required:**
   - Some files need transcoding
   - Enable transcoding in Emby settings

3. **Direct play issues:**
   - Disable "Direct Play" in integration options
   - This forces transcoding which may help compatibility

**Audio profile error:** Emby universal audio needs a verified, enabled browsing profile even when you play in the Home Assistant browser or on another target. Use [Reconfigure](CONFIGURATION.md#recover-an-existing-connection); don't sign into an unrelated Emby client to try to fix it.

**Continue Watching starts at the beginning:** This folder finds items with saved progress; selecting one does not seek. For intentional series resume, use [Resume an Emby Series](AUTOMATIONS.md#resume-an-emby-series) on an active Emby player.

---

## Performance Issues

### High CPU/Memory Usage

**Symptoms:**
- Home Assistant using excessive resources
- Slow dashboard

**Solutions:**

1. **Increase scan interval:**
   - Default 10 seconds may be too frequent
   - Try 30 or 60 seconds

2. **Enable WebSocket:**
   - WebSocket reduces polling load
   - More efficient for real-time updates

3. **Check entity count:**
   - Many Emby sessions = many entities
   - Use "Ignored Devices" to filter unnecessary devices

### Slow Media Browsing

**Symptoms:**
- Browse Media takes long to load
- Timeouts when browsing large libraries

**Solutions:**

1. **Browse cache:**
   - Results are cached to improve performance
   - First load will be slower

2. **Large libraries:**
   - Use category filters (A-Z, Genre, Year)
   - Avoid browsing root of very large libraries

3. **Network speed:**
   - Slow network between HA and Emby affects browsing
   - Check network connectivity

### Emby Server Becomes Sluggish

**Symptoms:**
- Emby server response times increase
- Server CPU spikes when HA is running
- API rate limit warnings

**Solutions:**

1. **Check WebSocket status:**
   - Download diagnostics (see below)
   - Look for `"websocket_enabled": true`
   - If WebSocket is disconnected, the integration falls back to polling

2. **Increase polling intervals:**
   - Go to **Settings** → **Devices & Services** → **Emby Media** → **Configure**
   - Increase **Library Scan Interval** to 12 or 24 hours
   - Increase **Server Scan Interval** to 30 minutes or 1 hour

3. **Check for automation loops:**
   - Automations that trigger on Emby state changes may cause feedback
   - Add conditions to prevent rapid-fire triggers

4. **Review efficiency metrics:**
   - Download diagnostics
   - Check `efficiency_metrics.api_calls` for high-frequency endpoints
   - Check `efficiency_metrics.websocket.messages_received` is non-zero

5. **Single integration per server:**
   - Don't add the same Emby server multiple times
   - Use user selection for multi-user scenarios

> For detailed efficiency information, see **[Efficiency Best Practices](EFFICIENCY.md)**

---

## Getting Diagnostics

When reporting issues, include diagnostic information:

### Download Diagnostics

1. Go to **Settings** → **Devices & Services**
2. Find **Emby Media**
3. Click the three dots (⋮)
4. Click **Download Diagnostics**

Starting in v0.16.0, entry diagnostics contain server health, connection and
coordinator status, aggregate session counts, cache and coalescing statistics,
request counts/timings/errors by category, and an artwork policy summary.
Device diagnostics distinguish server and client health; a client download
contains availability and basic playback flags, not what it is playing.
Diagnostics use existing snapshots and do not make new requests to Emby.

The integration does not include entry configuration, credentials, server or
profile IDs, policy mappings, individual session records, media titles, or
request paths. `server_info.server_id` is no longer present. Existing YAML
artwork policies still use the same keys. Administrators can find the server
ID under **Configure → Artwork access**; see
[Finding IDs in the configuration reference](CONFIGURATION.md#artwork-access-by-home-assistant-user)
if you need the server ID for a new policy.

**Before sharing:** Review the downloaded file. Home Assistant can put the
server or device name in the filename even when the diagnostic payload omits
it. Rename it to something generic and share only what is relevant. Review
and redact debug logs separately; logs are not diagnostic payloads.

### Artwork Proxy: Collect Live Evidence

Use this checklist for [the artwork timeout and profile isolation check (#494)](https://github.com/troykelly/homeassistant-emby/issues/494).

#### Live load and timeout check (one authorization context)

1. Send one authenticated `GET /api/` to the configured Home Assistant instance with a five-second timeout and redirects disabled. Report the HTTP status or connection error, not the URL or token. A connection refusal means the endpoint was not reachable; it does not test the token or the artwork proxy.
2. Confirm that the integration is loaded. In one authorized Home Assistant context, use artwork URLs issued by the integration for approved test items on a live Emby server. For example, send 50 requests with up to 10 in flight at once through the Home Assistant artwork proxy, not directly to Emby. Use a client that sends every request rather than serving it from its own cache. Include distinct items and variants as well as repeated requests. Use cold and warm proxy-cache runs where you can establish those states safely. Report unverified cache state as unknown.
3. The proxy uses a fixed, non-configurable 10-second timeout (`IMAGE_FETCH_TIMEOUT`) for each upstream Emby artwork fetch. For an image identified as larger than 2 MiB, the initial fetch can be followed by a separate streaming fetch, each with its own timeout. A timeout during the initial fetch returns HTTP 504; a timeout while reading the streamed body can truncate a response that already started with HTTP 200.
4. For each run, record the total requests, concurrency, counts of distinct items and variants, variants tested (such as image type and size), initial proxy cache state, and configured upstream fetch timeout (fixed and non-configurable at 10 seconds per fetch). Measure client-side end-to-end time separately, from request start through the last byte. A complete, successful response can take more than 10 seconds; the upstream timeout is not a client-side deadline. Record each HTTP status (if received), whether the image body was complete, and the elapsed time or time to failure. For every incomplete request, record the specific error or timeout outcome (including whether it was an upstream timeout, client timeout, or another failure). Count non-image responses as failures, including HTTP 200 responses with a non-image content type. Report counts by outcome, including HTTP 504, incomplete HTTP 200 responses, non-image responses and client timeouts, and the maximum and p95 elapsed times for completed responses. If you use an end-to-end latency target, state and justify it separately.

[Prior signed-proxy load evidence for #494](https://github.com/troykelly/homeassistant-emby/issues/494#issuecomment-7689160171) reports 300 HTTP 200 responses at concurrency 60 (maximum 2.327 seconds, p95 2.214 seconds). This is historical load evidence only; it does not establish profile isolation.

#### Check artwork profile isolation

Use the [artwork access policy](CONFIGURATION.md#artwork-access-by-home-assistant-user) in Options or YAML to map two authenticated Home Assistant viewers to enabled Emby profiles with different access to the same test item. YAML is authoritative where configured. Use verified HTTPS to Emby, and turn off both compatibility settings for this check. A signed URL authenticates the URL, not the viewer. Requests without separate viewer authentication cannot verify the mapping; some dashboard cards may use only signed URLs.

Test the same approved item and variant through the proxy with each viewer separately authenticated. Verify that the allowed viewer receives the artwork and that the restricted viewer receives no artwork bytes, including after an allowed request warms the proxy cache. Record the allow and deny outcomes separately. If neither receives artwork, check the request's authentication and whether Emby can confirm that the allowed profile can see the item. Status or timing alone, comparisons between allowed responses, and direct Emby requests do not establish proxy isolation. This checks proxy images only, not browse, streams, titles or other Home Assistant metadata.

Report only redacted evidence for either check. Do not include raw images, signed URLs, tokens, API keys, server addresses, or user, profile, and item identifiers.

### Check Logs

1. Go to **Settings** → **System** → **Logs**
2. Filter for `embymedia` entries
3. Look for ERROR or WARNING messages

### Enable Debug Logging

Add to `configuration.yaml`:

```yaml
logger:
  default: info
  logs:
    custom_components.embymedia: debug
```

Restart Home Assistant and reproduce the issue.

---

## Reporting Issues

### Before Opening an Issue

1. **Search existing issues**: [GitHub Issues](https://github.com/troykelly/homeassistant-emby/issues)
2. **Check discussions**: [GitHub Discussions](https://github.com/troykelly/homeassistant-emby/discussions)
3. **Review this troubleshooting guide**

### Choose the Right Template

When opening an issue, use the appropriate template:

| Issue Type | Template | Use When |
|------------|----------|----------|
| **[Bug Report](https://github.com/troykelly/homeassistant-emby/issues/new?template=1_bug_report.yml)** | Something isn't working | Features broke or behave unexpectedly |
| **[Feature Request](https://github.com/troykelly/homeassistant-emby/issues/new?template=2_feature_request.yml)** | New functionality | Suggesting improvements or new features |
| **[Connection Issue](https://github.com/troykelly/homeassistant-emby/issues/new?template=3_connection_issue.yml)** | Can't connect | Setup problems, authentication, network issues |
| **[Help/Question](https://github.com/troykelly/homeassistant-emby/issues/new?template=4_help_question.yml)** | Need assistance | How-to questions, clarifications |
| **[Compatibility](https://github.com/troykelly/homeassistant-emby/issues/new?template=5_compatibility_issue.yml)** | Broke after update | HA updates, Marketplace or HACS issues, conflicts |

### Required Information

For **bug reports** and **connection issues**, you'll need:

- [ ] **Integration version** (Settings → Devices & Services → Emby Media → ⋮ → Integration info)
- [ ] **Home Assistant version** (Settings → About)
- [ ] **Emby Server version** (Emby Dashboard → About)
- [ ] **Debug logs** (see [Enable Debug Logging](#enable-debug-logging) above)
- [ ] **Relevant diagnostics**, after reviewing the payload and filename (see [Download Diagnostics](#download-diagnostics))
- [ ] **Steps to reproduce** the issue

### Getting Debug Logs

**Method 1: Via UI (Easiest)**

1. Settings → Devices & Services → Emby Media
2. Click ⋮ → **Enable debug logging**
3. Reproduce your issue
4. Click ⋮ → **Disable debug logging** (downloads log file)

**Method 2: Via configuration.yaml**

```yaml
logger:
  default: info
  logs:
    custom_components.embymedia: debug
```

Open issues at: https://github.com/troykelly/homeassistant-emby/issues/new/choose

---

## Common Error Messages

| Error | Cause | Solution |
|-------|-------|----------|
| `Cannot connect to host` | Network/firewall issue | Check connectivity, firewall rules |
| `401 Unauthorized` | Invalid API key | Regenerate API key |
| `403 Forbidden` | Permission denied | Check user permissions |
| `Connection reset` | Server closed connection | Check server status |
| `Session not found` | Client disconnected | Reopen Emby on device |
| `WebSocket closed` | Connection dropped | Check network stability |

---

## Still Having Issues?

If this guide didn't solve your problem:

1. Search [existing issues](https://github.com/troykelly/homeassistant-emby/issues)
2. Check [Home Assistant Community](https://community.home-assistant.io/)
3. [Open a new issue](https://github.com/troykelly/homeassistant-emby/issues/new) with full details
