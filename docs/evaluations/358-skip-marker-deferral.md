# Issue #358: Emby skip-marker evaluation

## Result

Defer opt-in skip-marker actions. The marker contract is unverified, and the required sanitized stable-versus-preview fixtures are missing. Record this deferral on issue #358.

## Local evidence

- `origin/main` contains no skip-marker action, marker parsing, or marker-specific tests. A code and test search for credits, commercials, EDL, and skip markers found no relevant implementation or fixtures.
- The media player advertises the generic `SEEK` feature only when the session play state reports `can_seek`. Its seek method sends a seek command in ticks.
- This local behavior does not verify a read-only Emby marker contract, marker units, eligibility intervals, or exact-once action semantics.
- Issue #358 cites the Emby 4.11.0.19 preview and requests sanitized fixtures from stable 4.10 and a preview. No such fixtures are present in the repository.

## Limits

Emby 4.11 previews were not available to test. I could not verify a supported marker contract, timestamp units, or client behavior. The local code and tests do not support a safe implementation decision.

## Next evidence needed

Attach sanitized stable 4.10 and preview fixtures to issue #358. Verify marker names, presence rules, units, interval boundaries, and seek behavior against a supported Emby contract before implementation. Until then, do not add a skip action.
