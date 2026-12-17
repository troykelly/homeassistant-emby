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

## Update Emby Media

- **Marketplace:** Go to **Settings** → **Updates**. Select the Emby Media update, review the release notes, and install it. Restart Home Assistant to apply the update.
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
3. [Open a new issue](https://github.com/troykelly/homeassistant-emby/issues/new?template=bug_report.md) with:
   - Your Home Assistant version
   - Your Emby Server version
   - Installation method used
   - Relevant log entries

---

## Next Steps

- **[Configuration](CONFIGURATION.md)** — Connect to your Emby server
- **[Automations](AUTOMATIONS.md)** — Create powerful automations
- **[Services](SERVICES.md)** — Explore available service calls
