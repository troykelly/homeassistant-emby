# Known Issues

This document tracks known issues and planned fixes for the Home Assistant Emby integration.

---

## Legacy Issues

### Shared client device before Home Assistant 2026.8

**Severity:** Low (device page only; entities keep working)

**Affects:** Emby Media v0.9.21 and earlier on Home Assistant before 2026.8.0, with two or more Emby servers that report the same client. These Core versions are below the current minimum.

**Symptom:** The client appears as one device shared by all the servers. Its "Connected via" link shows only the server that was set up last.

**Cause:** Those Home Assistant versions merge devices that have the same identifier, and a device can have only one parent.

**Resolution:** [Upgrade Home Assistant before Emby Media](INSTALLATION.md#upgrade-from-home-assistant-before-202680). Core splits the shared device into one device per server and moves each entity to the matching device. Emby Media sets the parent link at the next setup. It does not change identifiers or move registry entries itself (#352).

---

## Resolved Issues

### 1. `via_device` Warning on Entity Registration (FIXED)

**Severity:** Warning (non-breaking)

**Introduced:** Phase 2

**Fixed In:** Phase 6

**Original Symptom:**
```
WARNING [homeassistant.helpers.frame] Detected that custom integration 'embymedia'
calls `device_registry.async_get_or_create` referencing a non existing `via_device`
('embymedia', '<server_id>'), with device info: {...}
```

**Root Cause:**
Media player entities reference the Emby server as their parent device via `via_device`, but the server device was not explicitly registered before the client entities were created.

**Resolution:**
Server device is now registered in `__init__.py:async_setup_entry()` before forwarding to platforms. The fix registers the Emby server as a device with manufacturer, model, name, and version before any entities are created.

**Location of Fix:**
- `custom_components/embymedia/__init__.py` - lines 89-100

---

## Issue Template

When adding new issues, use this template:

```markdown
### N. Issue Title

**Severity:** Critical / Warning / Minor

**Introduced:** Phase N

**Affected Versions:**

**Symptom:**

**Root Cause:**

**Location:**

**Impact:**

**Planned Fix:**

**Workaround:**
```
