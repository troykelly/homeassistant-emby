#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
DEV_VENV="$HOME/.local/ha-dev-venv"

# The historical test dependencies belong to a Python 3.13 environment.
# Do not install this checkout (which requires the newer runtime) into it.
if [[ ! -e "$DEV_VENV" && ! -L "$DEV_VENV" ]]; then
    uv venv --no-project --python '>=3.13.2,<3.14' "$DEV_VENV"
fi
"$DEV_VENV/bin/python" -c 'import sys; sys.exit(not (3, 13, 2) <= sys.version_info < (3, 14))'
uv pip install --python "$DEV_VENV/bin/python" -r "$repo_root/requirements_test.txt"

if [[ -f "$repo_root/.pre-commit-config.yaml" ]]; then
    (cd -- "$repo_root" && "$DEV_VENV/bin/pre-commit" install)
fi

# Append once to override aliases from older images on the persistent home volume.
for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
    for setup in \
        'export PATH="$HOME/.local/ha-dev-venv/bin:$PATH"' \
        'alias ha='"'\"\${HA_DEV_WORKSPACE:-/workspaces/homeassistant-emby}/scripts/develop\" --background'" \
        'alias halog='"'\"\${HA_DEV_WORKSPACE:-/workspaces/homeassistant-emby}/scripts/develop\" --logs'"; do
        if ! grep -Fxq -- "$setup" "$rc" 2>/dev/null; then
            printf '\n%s\n' "$setup" >> "$rc"
        fi
    done
done

# Keep the existing developer CLI bootstrap.
curl -fsSL https://raw.githubusercontent.com/troykelly/claude-skills/main/install.sh | bash
