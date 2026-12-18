# Marketplace release acceptance

After each stable Emby Media release becomes public, verify that **Home Assistant Marketplace** can discover it from an older installed release and extract the same asset users receive. A green GitHub release job or a public tag alone does not verify this path.

## Run the check

Use a separate Python environment with a supported Home Assistant Core that includes native Marketplace. This is a maintainer check, not a dependency of the integration or its minimum-Core test suite. Run the commands from the repository root. For example, to set up the verified Core **2026.12.2** environment with [uv](https://docs.astral.sh/uv/):

```bash
uv venv --python 3.14.2 ~/.local/ha-runtime-venv
uv pip install --python ~/.local/ha-runtime-venv/bin/python \
  homeassistant==2026.12.2 aiogithubapi==26.0.0
```

The check calls private Marketplace interfaces for release discovery and ZIP download. A newer Core version may require changes to the adapter.

```bash
~/.local/ha-runtime-venv/bin/python scripts/check_marketplace_upgrade.py \
  --installed v0.9.19 --expected v0.11.0
```

The command above reproduces the check while `v0.11.0` is the latest stable release. For the next stable release, set `--expected` to the new tag and `--installed` to the preceding stable tag (both must be on the first page of 30 public releases). The check deliberately fails if Marketplace selects a different tag.

The script sets only in-memory repository state to represent the older install. It feeds the public GitHub release list to native Marketplace, checks for a pending update, and asks Marketplace which version it would install. It requires that tag’s `hacs.json` to declare the ZIP and a stable Core floor, then checks compatibility and verifies that the native download request points to the listed `embymedia.zip` on GitHub. It compares the downloaded size and SHA-256 with GitHub’s public asset metadata **before** native ZIP extraction. It checks the extracted root files, domain, and version, then compares the parsed manifest to the manifest at the selected tag.

Record the Core version, installed and selected tags, public asset URL, and SHA-256 from the `PASS` line in the release record. If the check fails, record the failure instead of marking Marketplace delivery verified. For a public API rate limit, wait for the limit to reset before retrying.

The check needs only public GitHub access. It does not start Home Assistant, use credentials or `.env`, read Home Assistant configuration, or install anything. A digest match confirms agreement with GitHub’s metadata, not independent authenticity. Core 2026.12.2 checks archive paths, entry count, and total uncompressed size before extraction into a disposable directory. A pass does not verify a user’s GitHub connection, refresh queue, Repairs, update entity, or installed files. For reported stale updates, follow [Marketplace does not show a new update](INSTALLATION.md#marketplace-does-not-show-a-new-update).

## Run the offline tests

Use the same Core environment. These tests use native Marketplace logic with scripted responses and make no network requests:

```bash
~/.local/ha-runtime-venv/bin/python -m unittest discover -s scripts/tests -p test_check_marketplace_upgrade.py
```
