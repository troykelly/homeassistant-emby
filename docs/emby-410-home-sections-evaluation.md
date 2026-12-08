# Emby 4.10 Home Sections Evaluation

Issue #357 asks whether Emby exposes a supported, user-scoped API for its Emby 4.10 home sections, and whether the HA media browser should add them. This is a local evidence review. No live Emby 4.10 server was available, so no endpoint response or behavior was tested.

## Decision

**No-go for implementation on the evidence available.** The checked-in integration uses documented user-scoped endpoints for library views, items, latest items, and suggestions. It has no model or API method for ordered Home Sections, section filters, Spotlight settings, or per-section visibility. Public Emby help confirms server-configurable sections exist, but it does not document the response contract or a REST endpoint to retrieve them. Do not infer a supported API from the Emby Web UI or scrape it.

This is an evidence-based deferral, not proof that no supported endpoint exists. Revisit after an Emby 4.10 API contract or a live user-scoped response is available.

## Local repository evidence

- `custom_components/embymedia/api.py` has `async_get_user_views(user_id)` for `/Users/{user_id}/Views` (lines 1091-1107).
- `async_get_items(...)` supports ordinary paged user-item queries (lines 1109 onward).
- `async_get_latest_items(...)` queries `/Users/{user_id}/Items/Latest` and returns its response directly (lines 2480-2493).
- `async_get_suggestions(...)` queries `/Users/{user_id}/Suggestions` (lines 2495-2525).
- Media browsing uses user views and item queries; the local API and media-source code have no Home Sections or Spotlight method, response type, or tests.
- The issue cites Emby 4.10.0.40 as introducing dynamic media and Spotlight sections, but this checkout does not include a captured server response or API contract.

These observations describe the checked-out `origin/main` at `80e6bb9506331c93bf0f85859ba6ca0c8ed56825`.

## Acceptance details

| Question | Evidence-based conclusion |
| --- | --- |
| Versioned response shape | Not established. No versioned response shape is in the local client implementation or tests. |
| Emby 4.9 / no sections fallback | Current standard library views and browse paths exist. No Home Sections request exists, so their fallback behavior is not exercised or changed. |
| Seasonless episodes | Not established for home sections. Existing browse behavior does not prove how a curated section represents seasonless episodes. |
| Restricted Live TV views | Not established for home sections. Existing user-scoped library calls do not prove that a home-section endpoint enforces restrictions. |
| Section order and filters | No local section contract exists to preserve or test these. |
| Restricted item denial | Cannot be verified without the user-scoped endpoint contract and server response. Do not expose section results until this is established. |
| Per-page request limit | Existing item queries have `limit` and `start_index` parameters; no Home Sections paging contract is known. |
| Web UI scraping | Not proposed or performed. |

## External documentation

Emby's [Home Screen preferences documentation](https://emby.media/support/articles/apps/common/User-Prefs-HomeScreen.html) states that Emby Server 4.10.x adds custom sections, dynamic media, Spotlight views, sorting, library selection, and filters. It describes user-visible configuration, not a client REST response shape or endpoint. Emby's [4.10 release announcement](https://emby.media/community/topic/149571-new-emby-server-410040-released/) names Spotlight and dynamic-media home sections, but likewise does not establish the required API contract.

External pages were consulted as context only; no live server was queried. The project issue also notes the change is not a mandatory 4.9 migration and depends on #340.

## Recommendation

Keep the existing static media-browser views. Do not prototype server-curated sections until an official endpoint contract or a captured, versioned, user-scoped response is available. Then test section ordering, every filter, 4.9/no-section fallback, seasonless episodes, Live TV authorization, denial of restricted items, and bounded paging before opt-in support.
