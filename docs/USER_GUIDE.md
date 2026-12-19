# Emby Media User Guide

Use this guide to decide what to show in Home Assistant, who should see the
artwork, and where to play your media. See [Installation](INSTALLATION.md) and
the [Configuration Reference](CONFIGURATION.md) for setup.

This guide describes behavior as of [Emby Media v0.16.0](https://github.com/troykelly/homeassistant-emby/releases/tag/v0.16.0). It requires Home Assistant Core 2026.8.0 or later and Emby Server 4.9.1.90 or later (excluding beta previews).

## Who should see this poster?

Per-user artwork is a visibility check for images served through the Emby Media
artwork proxy. It does not pick another poster or personalize recommendations.

- **One Home Assistant admin:** If everyone who can see your dashboard can see
  the same artwork, leave the policy unset. Mapping your only login to an
  unrestricted Emby admin adds a check, not a different set of posters. The
  check can still hide artwork that Emby cannot verify.
- **Separate adult and child logins:** Map each Home Assistant user to the
  corresponding Emby profile. An adult can see a poster that a mapped child
  cannot, provided the image request authenticates that viewer separately and
  Emby confirms the item's visibility for the adult. The child's card can still
  show the title.
- **Shared wall tablet:** A tablet signed in to one Home Assistant account has
  one identity for everyone who uses it. Map a dedicated tablet login to a
  restricted Emby profile if that audience should see only family artwork.
  Check the actual dashboard cards on that account: a card that fetches a
  signed image without viewer authentication does not use the tablet mapping.

### Set up an artwork policy

As a Home Assistant administrator, open **Settings → Devices & services →
Emby Media → Configure → Artwork access** for the server. Enable the policy,
review the two independent allowances below, and add mappings using the named
Home Assistant users and Emby profiles. Missing or disabled accounts are
marked separately from failed lookups. Neither condition automatically removes
a saved restriction. Disabling the policy retains the saved settings for
re-enabling later. This is separate from selecting the browsing profile.

Existing YAML policies still work and take precedence. The Artwork access
screen displays their effective settings and server ID without offering edits.
Removing YAML and restarting resumes any previously saved native policy, or
the normal Home Assistant-authenticated behavior if none was saved. If you want
to move a YAML policy into Options, plan the change using the
[migration guidance](CONFIGURATION.md#artwork-access-by-home-assistant-user)
before removing it; settings are never copied automatically.

### Choose the compatibility settings

The two exceptions below independently default to `true` for a server with a
policy. Turning off one does not turn off the other. In Options, these are
**Allow unmapped users** and **Allow shared signed URLs**.

| Setting | `true` (default) | `false` |
|---------|------------------|---------|
| `allow_unmapped_users` | An authenticated Home Assistant viewer without a mapping can get artwork without an Emby profile check. | Deny requests from separately authenticated viewers without a mapping. |
| `allow_shared_urls` | A valid signed image URL can display artwork without a profile check if the request has no separate viewer authentication. | Deny signed-only image requests. This can leave dashboard posters blank, even for a mapped admin. |

The signature authenticates the URL, not the person viewing it. To require a
mapped viewer on every proxy image request, turn **both** settings off and map
the authorized users. Test the dashboard as each of those users before relying
on it. See [Artwork Access by Home Assistant User](CONFIGURATION.md#artwork-access-by-home-assistant-user)
for policy details and verification.

For a mapped viewer, the proxy denies the image if it cannot confirm that an
enabled Emby profile can see the exact item. An Emby timeout, an unsupported
item type, or an item missing from the bounded search can cause a blank poster
even when you expect access. Neither compatibility setting restores that image
for a request that authenticates the mapped viewer.

**This is not a library privacy control.** It does not change Emby
permissions, direct Emby access, dashboard access, browsing, playback or
streams. It does not hide titles, counts or other metadata in entities. Do not
place sensitive titles or artwork from other sources on a shared dashboard.

## Choose the right feature

| You want to… | Use… | What determines the result |
|--------------|------|----------------------------|
| See a particular library in Home Assistant | The entry's [browsing profile](CONFIGURATION.md#user-selection) | A single named Emby profile per server entry. It does not change with the Home Assistant login or the active Emby client. |
| Show what to watch next | Discovery sensors and their companion images | Next Up, Continue Watching, Recently Added and Suggestions come from Emby for the configured profile. With discovery enabled and no profile selected, the integration can expose discovery entities for all Emby users, even though library browsing is off. Choose the intended entities for each dashboard. |
| Browse without an Emby player, or play on a compatible Home Assistant target | The **Emby** source under **Media** | Media Source lists the selected profile's libraries and resolves playable items to signed Home Assistant stream URLs. The target must support the stream format. |
| Pause the living-room TV or change its volume | The TV's Emby `media_player` entity | Controls operate on an active Emby client session. Available controls depend on that client's capabilities. The artwork mapping does not change them. |

## Browse without an Emby player

Open **Media → Emby → your server** in Home Assistant. You can browse with no
active Emby session and no Emby player entities. Select a playable item (such
as a movie, episode, track or home video) to use the browser or a compatible
target. If Media says the profile is missing or disabled, use the server
entry's [Reconfigure](CONFIGURATION.md#recover-an-existing-connection) menu, not
the Media screen. An empty folder after a successful browse is not the same as
a profile error.

**Continue Watching** and **Favorites** appear after the libraries in both
**Media → Emby** and an Emby player's browse screen. Both use the server
entry's selected Emby profile. Continue Watching helps you find items with
saved progress; selecting an item is ordinary playback, not an automatic
seek to that position.

**Resume a series on an Emby player:** Use the explicit
[`media_player.play_media` action](AUTOMATIONS.md#resume-an-emby-series) with
`resume_series:<series-id>`. It selects one episode using the configured
profile's progress and starts it at the position Emby reports. This needs a
specific, active Emby player and is not a control in the global Media browser.

**Keyboard tip:** If focus is hard to see in Grid, open the Media three-dot menu
and choose **List**. Press **Tab** to focus the named item row and **Enter** to
play it. This native Home Assistant workaround was verified on Core 2026.12.2.

**Large libraries:** **Next page** and **Previous page** move through large
folders in either Media browse path. The Home Assistant text filter matches
only the current page. For example, clear it and move to the next page if a
title is not on the first page. Open **All Movies** in a movie library or
**All Series** in a TV library for a flat alphabetical list. Series still open
into seasons. Pick an A–Z folder instead to narrow the library before paging;
for movies and shows, **#** groups titles that Emby sorts before A.
Artist and album **#** folders can still show few or no matches on one page
even when a later page contains matches.

## Voice control and title search

Home Assistant can browse the selected profile's library. Emby Media also
provides scoped search to Home Assistant callers that support its media
search interface. This does not register your Emby library as a title catalog
in Google Home or Alexa and does not guarantee free-form title commands in
Assist. Exposing a player may allow basic controls, depending on the assistant
and player. For a specific title or series, create a Home Assistant script
that targets your Emby player and uses the native Emby item ID (or the
[explicit resume selector](AUTOMATIONS.md#resume-an-emby-series)). Expose that
script to your assistant if it supports scripts.

## Use Emby Media away from home

For example, to browse from your phone while away, connect to your Home
Assistant instance. Home Assistant still has to reach Emby. When you play a
Media Source stream, the browser or player must reach the Home Assistant URL it
receives. The target does not need an Emby API key or direct access to Emby.
For a remote Emby server, use a reachable [HTTPS endpoint](CONFIGURATION.md#connection-examples)
with a trusted certificate. Using Home Assistant remotely does not require
making a local Emby server public. Do not share full signed URLs.
