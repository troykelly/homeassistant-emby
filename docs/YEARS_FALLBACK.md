# Years fallback policy and live measurement (#490)

## Probe policy

The client tries `GET /Years` once for each `(user, parent library, item type)` scope. An HTTP 404 marks that scope unsupported for the lifetime of that client. Server errors and invalid JSON do not mark a scope unsupported, because they may be transient. Later cold-cache requests skip `/Years` and use the paged `/Users/{user}/Items` fallback. A successful non-empty response remains cached under the existing five-minute browse-cache policy. An empty successful response does not mark `/Years` unsupported. A new client may probe again, so server recovery and capability changes can take effect after reconnect.

This policy does not share capability between users or libraries. The fallback response remains user-scoped through `/Users/{user}/Items`; Emby does not document a grouped distinct-year response on this item-list endpoint. A grouped response path is deferred: the supported endpoint documented for item queries returns item rows, and the current fallback returns distinct years without retaining the full library. Implementing grouping requires a confirmed Emby server endpoint or contract and a representative response test.

## Live measurement

The measurement ran on 2026-12-08 against the configured live Emby server (version 4.10.2.0), the first returned user, and the current fallback request shape. It issued 136 sequential requests for 67,760 rows and returned 100 distinct years. The run completed the scan in 324,640.47 ms. Compact JSON payload totaled 60,444,009 bytes; the largest page was 490,513 bytes. The largest single request took 3,322.07 ms. A 50 ms asyncio sampler recorded 6,320 loop-lag samples: maximum 137.42 ms and p95 1.72 ms.

These figures describe one live run and one user/library scope; they do not establish a general performance bound. The server reported TotalRecordCount=67,760 on the first page. The user ID and server address are omitted from this record.

## Measurement method

The measurement called `EmbyClient._extract_years_from_items()` against the configured live server. It measured each returned parsed response as compact UTF-8 JSON (`json.dumps(..., separators=(",", ":"))`), request wall time with `time.perf_counter()`, and event-loop delay against a 50 ms asyncio sleep cadence. It did not include HTTP headers, transfer framing, TLS overhead, or JSON serialization cost inside the server.
