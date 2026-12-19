# Installation Guide

Get Emby Media for Home Assistant up and running in minutes.

## Prerequisites

| Requirement | Minimum Version |
|-------------|----------------|
| **Home Assistant** | 2026.8.0+ |
| **Emby Server** | 4.9.1.90+ |
| **Network** | HA must reach Emby server |

## Choose an installation method

| Your Home Assistant version | Recommended method |
|-----------------------------|--------------------|
| 2026.11 or later | [Home Assistant Marketplace](#home-assistant-marketplace) |
| 2026.8.0 through 2026.10.x | [HACS](#hacs-legacy) |
| Any supported version without Marketplace or HACS | [Manual installation](#manual-installation) |

Already installed with HACS? Follow [Upgrade from HACS to Marketplace](#upgrade-from-hacs-to-marketplace). Use only one installation method for Emby Media.

### Home Assistant Marketplace

[Marketplace](https://www.home-assistant.io/integrations/marketplace/) comes with Home Assistant 2026.11 and later. You do not need to install HACS.

1. Sign in as a Home Assistant administrator and open **Settings** → **Marketplace**.
2. Accept the Marketplace warning if this is your first visit.
3. Select **Add from link** in the upper-right corner.
4. Enter `https://github.com/troykelly/homeassistant-emby` in **GitHub link**. If prompted, follow the [GitHub connection steps](https://www.home-assistant.io/integrations/marketplace/#connecting-your-github-account).
5. Select **Add**. If Marketplace asks for a type, choose **Integration** and select **Add** again.
6. Select **Emby Media** from the list. If you already added the repository, search for `troykelly/homeassistant-emby` to find it.
7. Select **Install**, review the version, and select **Install** again to confirm.
8. Follow the restart prompt if one appears, then follow [Set up Emby Media](#set-up-emby-media).

### Upgrade from HACS to Marketplace

1. [Create a Home Assistant backup](https://www.home-assistant.io/common-tasks/general/#backups) before the Home Assistant update.
2. Update Home Assistant to 2026.11 or later. Do not uninstall HACS or remove the Emby Media integration first.
3. Let Home Assistant start. [Marketplace migrates HACS installations automatically](https://www.home-assistant.io/integrations/marketplace/#coming-from-hacs), including custom repositories and their update entities.
4. Open **Settings** → **Marketplace**, accept the warning if prompted, and check that **Emby Media** appears as installed. Reconnect GitHub if Marketplace prompts you to do so for custom repository updates.
5. Check your existing Emby Media entry under **Settings** → **Devices & services**. Do not add it again. If Emby Media does not appear as installed in Marketplace, check **Settings** → **System** → **Repairs** and the logs before changing your setup.

### HACS (legacy)

Use HACS on supported releases older than Home Assistant 2026.11. If you do not have HACS, follow the [HACS download guide](https://www.hacs.xyz/docs/use/download/download/) and [initial configuration guide](https://www.hacs.xyz/docs/use/configuration/basic/) first.

1. Open **HACS** in Home Assistant.
2. Open the three-dot menu and select **Custom repositories**.
3. Enter `https://github.com/troykelly/homeassistant-emby`, select **Integration** as the type, and select **Add**.
4. Search for **Emby Media** and open the repository.
5. Select **Download**, choose a compatible version, and confirm the download.
6. Restart Home Assistant and follow [Set up Emby Media](#set-up-emby-media).

### Manual installation

Home Assistant 2026.8.0 is the minimum supported Core version. HACS checks the declared floor; manually extracting the ZIP bypasses that check. Check your Core version before choosing the release.

1. Open [GitHub Releases](https://github.com/troykelly/homeassistant-emby/releases) and select a compatible stable release.
2. Download **`embymedia.zip`** under **Assets**, not the source code archive.
3. Create an `embymedia` folder inside `custom_components` in your Home Assistant configuration directory (usually `/config`). Create `custom_components` first if it does not exist.
4. Extract the ZIP contents directly into `custom_components/embymedia/`. Check that `manifest.json` and `__init__.py` are directly inside `embymedia/`.
5. Restart Home Assistant and follow [Set up Emby Media](#set-up-emby-media).

<details>
<summary>📁 Expected folder structure</summary>

```
config/
├── configuration.yaml
├── secrets.yaml
└── custom_components/
    └── embymedia/
        ├── __init__.py
        ├── manifest.json
        ├── api.py
        ├── config_flow.py
        └── ... (other files)
```

</details>

## Set up Emby Media

1. [Create an API key in Emby](CONFIGURATION.md#1-get-your-api-key).
2. In Home Assistant, go to **Settings** → **Devices & services** → **Add integration** if the setup dialog is not already open.
3. Search for **Emby Media**. Choose **Emby Media**, not the built-in **Emby** integration.
4. Enter your Emby Server connection details and API key, then submit. See [Configuration](CONFIGURATION.md) for the available options.
5. Choose an enabled Emby browsing profile for library access, or choose **No browsing profile** to leave browsing off. See [User Selection](CONFIGURATION.md#user-selection) for what else requires a profile.

## Update Emby Media

- **Marketplace:** Go to **Settings** → **Updates**. Select the Emby Media update, review the release notes, and install it. Restart Home Assistant to apply the update. If the update is missing, see [Marketplace does not show a new update](#marketplace-does-not-show-a-new-update).
- **HACS:** Open the Emby Media repository in **HACS**, download the new compatible release, and restart Home Assistant.
- **Manual:** Back up Home Assistant. Replace only the `custom_components/embymedia/` folder with the contents of the new release ZIP. Restart Home Assistant.

For all methods, keep your existing Emby Media entry in **Devices & services**. An update does not require you to configure it again.

### Upgrade from Home Assistant before 2026.8.0

1. [Create a Home Assistant backup](https://www.home-assistant.io/common-tasks/general/#backups).
2. Update Home Assistant Core to 2026.8.0 or later before you update Emby Media. If you cannot update Core, keep [Emby Media v0.9.21](https://github.com/troykelly/homeassistant-emby/releases/tag/v0.9.21).
3. Let Home Assistant start and migrate the device registry. Keep your Emby Media entries; do not remove and re-add the integration.
4. Update Emby Media and restart Home Assistant. In **Settings** → **Devices & services**, check each client's **Connected via** link.

If two Emby servers reported the same client, Home Assistant splits the shared device into one device per server and moves the existing entities to the correct devices. Emby Media keeps its identifiers, and your entity IDs do not change. Review automations and scripts that target the old shared **device** ID. Select the client under the correct server if necessary.

---

## Troubleshooting Installation

### Marketplace does not show a new update

1. In **Settings** → **Marketplace**, find `troykelly/homeassistant-emby`. Confirm **Emby Media** is listed as an **installed** custom repository. A repository you only added, or files installed manually, do not establish a Marketplace-managed install.
2. Check that Marketplace has a [connected GitHub account](https://www.home-assistant.io/integrations/marketplace/#connecting-your-github-account). Reconnect if Marketplace prompts you. The public catalog and installed custom repositories do not use the same refresh path.
3. Let Home Assistant finish startup. In Core **2026.12.2**, Marketplace queues a refresh of installed custom repositories at startup when GitHub is connected, then checks in the background every **48 hours**. Other Core versions can use a different interval. A release can be public before your instance sees it.
4. Compare the Marketplace page with the [latest stable GitHub release](https://github.com/troykelly/homeassistant-emby/releases/latest). In **Developer tools** → **States**, find the Emby Media Marketplace `update` entity and compare `installed_version`, `latest_version`, and `skipped_version`. If `latest_version` still shows an old tag, check refresh and connectivity. If a newer `latest_version` matches `skipped_version`, Home Assistant hides that update; use the `update.clear_skipped` action on that entity if you want it offered again. Check the release’s Core requirement before installing.
5. Check **Settings** → **System** → **Repairs** and **Logs** for Marketplace, GitHub connection, or rate-limit messages. If GitHub reports a rate limit, wait for it to reset instead of repeatedly refreshing or restarting.

If it stays stale, report the Core version, the repository URL and its installed status, the three version values or whether the update entity is absent or unavailable, whether GitHub is connected, and the time and time zone of the last startup or refresh. Include only relevant, redacted Repair or log excerpts. Do not share tokens, device codes, `.env`, or configuration files. Do not remove or reinstall Emby Media to diagnose a stale update. These steps apply to native Marketplace, not HACS.

Maintainers can verify the public release separately with the [Marketplace release acceptance check](marketplace-release-acceptance.md).

### Repair or reinstall without editing storage

1. [Create a Home Assistant backup](https://www.home-assistant.io/common-tasks/general/#backups). In **Settings → Devices & services**, look for an existing **Emby Media** entry for that server. Removing the downloaded integration files or the package repository does not necessarily remove the configured entry.
2. If the entry exists, restore missing files using the same installation method and restart Home Assistant. Check **Repairs** and **Logs** if it does not load. If the connection or profile changed, [Reconfigure the existing entry](CONFIGURATION.md#recover-an-existing-connection) instead of adding it again. An "already configured" message means you should look for the existing entry, not create another one with another address.
3. If you intentionally want a clean setup, remove only the intended server entry using its **Delete** option in **Devices & services**. This can remove associated entities and break dashboard or automation references. Check those references first. Reinstall using one supported method if the files are missing, then restart and [set up Emby Media](#set-up-emby-media).

Do not edit `.storage` files or delete registry records to get past a duplicate-entry message. If the entry is not visible or deletion fails, report the issue with redacted logs. For a stale Marketplace update, use the [update checklist](#marketplace-does-not-show-a-new-update) instead of reinstalling.

### Integration Not Showing Up

**Check the logs:**
- **Settings** → **System** → **Logs**
- Look for errors mentioning `embymedia` or `custom_components`

**Verify files exist:**
```
custom_components/embymedia/__init__.py
custom_components/embymedia/manifest.json
```

**Check file permissions (Linux):**
```bash
chmod -R 755 custom_components/embymedia
```

**Clear browser cache:**
- Hard refresh: `Ctrl+Shift+R` (Windows/Linux) or `Cmd+Shift+R` (Mac)
- Try incognito/private mode

**Restart again:**
- Sometimes a second restart is needed

### Version Compatibility

| Home Assistant | Emby Media | Emby Server |
|---------------|------------|-------------|
| 2026.8.0+ | Current release | 4.9.1.90+ |
| 2025.11.3 through 2026.7.x | v0.9.21 (legacy) | 4.9.1.90+ |

---

## Getting Help

1. Check [existing issues](https://github.com/troykelly/homeassistant-emby/issues)
2. Search [Home Assistant Community Forums](https://community.home-assistant.io/)
3. [Open a new issue](https://github.com/troykelly/homeassistant-emby/issues/new?template=1_bug_report.yml) with:
   - Your Home Assistant version
   - Your Emby Server version
   - Installation method used
   - Relevant, redacted log entries

---

## Next Steps

- **[Configuration](CONFIGURATION.md)** — Connect to your Emby server
- **[Automations](AUTOMATIONS.md)** — Create powerful automations
- **[Services](SERVICES.md)** — Explore available service calls
