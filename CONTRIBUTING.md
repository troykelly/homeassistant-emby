# Contributing to Emby Media for Home Assistant

Thank you for your interest in contributing! This document provides guidelines for contributing to the project.

## Code of Conduct

Please be respectful and constructive in all interactions. We welcome contributors of all skill levels.

## Ways to Contribute

### Reporting Issues

We use GitHub issue templates to help you provide the right information. Choose the template that best fits your issue:

| Template | Use When |
|----------|----------|
| [Bug Report](https://github.com/troykelly/homeassistant-emby/issues/new?template=1_bug_report.yml) | Something isn't working as expected |
| [Feature Request](https://github.com/troykelly/homeassistant-emby/issues/new?template=2_feature_request.yml) | Suggesting new functionality |
| [Connection Issue](https://github.com/troykelly/homeassistant-emby/issues/new?template=3_connection_issue.yml) | Setup, authentication, or network problems |
| [Help/Question](https://github.com/troykelly/homeassistant-emby/issues/new?template=4_help_question.yml) | Need assistance or clarification |
| [Compatibility](https://github.com/troykelly/homeassistant-emby/issues/new?template=5_compatibility_issue.yml) | Issues after HA or integration updates |

**Before submitting:**
1. Check [existing issues](https://github.com/troykelly/homeassistant-emby/issues) for duplicates
2. Review the [troubleshooting guide](docs/TROUBLESHOOTING.md)
3. Gather required information (versions, logs, etc.)

See [Reporting Issues](docs/TROUBLESHOOTING.md#reporting-issues) for detailed instructions on gathering logs and diagnostics

### Improving Documentation

- Fix typos or unclear instructions
- Add examples
- Improve troubleshooting guides

### Code Contributions

## Development Setup

### Prerequisites

- Python 3.13 for the pinned legacy regression lane; Python 3.14.2 or later for supported Core versions
- Home Assistant development environment
- Git

### Clone and Install

```bash
git clone https://github.com/troykelly/homeassistant-emby.git
cd homeassistant-emby

# Create the pinned legacy regression environment
python3.13 -m venv venv
source venv/bin/activate  # Linux/Mac
# or: venv\Scripts\activate  # Windows

# Install dependencies
pip install -r requirements_test.txt
```

### Running Tests

```bash
# Run all tests
pytest tests/

# Run with coverage
pytest tests/ --cov=custom_components.embymedia --cov-report=term-missing

# Run specific test file
pytest tests/test_media_player.py -v

# Run specific test
pytest tests/test_media_player.py::test_play_media -v
```

### Supported Home Assistant Core acceptance

The minimum CI lane uses Python 3.14.2, Home Assistant Core 2026.8.0,
matching Core stubs, and `pytest-homeassistant-custom-component==0.13.354`.
Use this environment for linting, formatting, and type checking as well as testing:

```bash
uv venv --python 3.14.2 .venv-minimum
uv pip install --python .venv-minimum/bin/python -r requirements_test_base.txt \
  'homeassistant==2026.8.0' 'pytest-homeassistant-custom-component==0.13.354' \
  'homeassistant-stubs==2026.8.0'
uv pip check --python .venv-minimum/bin/python
.venv-minimum/bin/python -m pytest tests/ \
  --cov=custom_components.embymedia --cov-report=term-missing --cov-fail-under=100
```

The pinned Python 3.13 lane still runs the pre-2026.8 shared-device regression.

#### Current stable Core

Use [uv](https://docs.astral.sh/uv/) and a **fresh, separate** Python 3.14.2 or later
environment for Home Assistant Core 2026.12.2. The official
`pytest-homeassistant` package pins the same Core release. Do not install
`requirements_test.txt` or the legacy pytest plugin in this environment.

From the repository root:

```bash
uv venv --python '>=3.14.2,<3.15' .venv-stable
uv pip install --python .venv-stable/bin/python 'pytest-homeassistant==2026.12.2' 'pytest-cov==7.1.0' pyyaml

# Full suite with the same coverage threshold as CI
.venv-stable/bin/python -m pytest -p pytest_homeassistant tests/ \
  --cov=custom_components.embymedia --cov-report=term-missing --cov-fail-under=100

# Device registry and DeviceInfo regressions (#352)
.venv-stable/bin/python -m pytest -p pytest_homeassistant -ra \
  tests/test_device_links_352.py tests/test_image_discovery.py
```

Keep `-p pytest_homeassistant` before the test paths. It imports Core before
pytest auto-loads plugins such as `respx`, which can otherwise import `httpx`
before Core installs its `httpx2` alias. Both commands use the real Core and
its test fixtures, not a live Home Assistant or Emby instance. On current
Core, the registry tests cover per-entry client devices, their parent links
after reload, and migration from a shared registry row. Only the test specific
to the pre-2026.8 shared registry is skipped in the targeted run.

### Type Checking

```bash
.venv-minimum/bin/mypy custom_components/embymedia/
```

### Linting

```bash
.venv-minimum/bin/ruff check custom_components/embymedia/ tests/
.venv-minimum/bin/ruff format --check custom_components/embymedia/ tests/
```

## Development Guidelines

### Test-Driven Development (TDD)

This project follows strict TDD:

1. **Write a failing test first**
2. **Write minimal code to pass the test**
3. **Refactor while keeping tests green**

No code without a test. No exceptions.

### Type Safety

- **Never use `Any` type** (except `**kwargs: Any` when required by HA overrides)
- Use `TypedDict` for API responses
- Use `dataclasses` for internal models
- Modern syntax: `str | None` not `Optional[str]`

### Code Style

- Use `from __future__ import annotations`
- Explicit return types on all functions
- Type all class attributes
- Use `_attr_*` pattern for entity attributes
- Never do I/O in properties

### Research Before Implementing

If your implementation fails twice:

1. Stop coding
2. Read official documentation
3. Examine working implementations in HA core
4. Understand before trying again

## Issue-Driven Development

**All work must be linked to a GitHub Issue.** This is enforced - PRs without linked issues will be rejected.

### Workflow

1. Check the [project board](https://github.com/users/troykelly/projects/3) for issues
2. Create an issue if one doesn't exist for your work
3. Create a branch: `issue-{N}-{short-description}`
4. Commit with issue reference: `type(scope): message (#N)`
5. Create PR with `Fixes #N` in the body

### Branch Naming

```
issue-42-fix-websocket-reconnect
issue-123-add-playlist-service
```

## Pull Request Process

1. **Find or create an issue** for your work
2. **Fork the repository**
3. **Create a feature branch**: `git checkout -b issue-{N}-description`
4. **Make your changes**
5. **Run the full test suite**: `pytest tests/ --cov`
6. **Run type checking**: `mypy custom_components/embymedia/`
7. **Run linting**: `ruff check . && ruff format --check .`
8. **Commit with issue reference**: `fix(scope): message (#N)`
9. **Push to your fork**
10. **Open a Pull Request** with `Fixes #N` in the body

### PR Requirements

- [ ] All tests pass
- [ ] 100% test coverage maintained
- [ ] Type checking passes
- [ ] Linting passes
- [ ] Documentation updated if needed
- [ ] Commit messages are clear

### Commit Message Format

```
type(scope): short description (#issue)

Longer description if needed.
```

**Types:** `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`

**Scopes:** `api`, `media-player`, `config-flow`, `websocket`, `sensor`, `services`, `browse`

**Examples:**
```
fix(websocket): handle reconnection on server restart (#42)
feat(services): add playlist creation service (#123)
test(media-player): add volume control edge cases (#7)
```

## Project Structure

```
custom_components/embymedia/
├── __init__.py           # Integration setup
├── manifest.json         # Integration metadata
├── config_flow.py        # UI configuration
├── const.py              # Constants, TypedDicts
├── coordinator.py        # DataUpdateCoordinator
├── entity.py             # Base entity class
├── api.py                # Emby API client
├── models.py             # Dataclasses
├── media_player.py       # Media player entity
├── remote.py             # Remote entity
├── notify.py             # Notify entity
├── button.py             # Button entity
├── media_source.py       # Media source provider
├── browse.py             # Media browser helpers
├── image.py              # Image proxy
├── services.py           # Custom services
├── websocket.py          # WebSocket client
├── cache.py              # Response caching
├── exceptions.py         # Custom exceptions
├── diagnostics.py        # Diagnostic download
└── device_trigger.py     # Automation triggers

tests/
├── conftest.py           # Pytest fixtures
├── test_*.py             # Test files
```

## Getting Help

- Open a [discussion](https://github.com/troykelly/homeassistant-emby/discussions)
- Ask in your PR if you're stuck
- Review existing code for patterns

## Maintainer Notes

### Verify Marketplace delivery

After publishing a stable release, follow the [Marketplace release acceptance procedure](docs/marketplace-release-acceptance.md) to confirm that native Marketplace discovers the update and downloads the correct public release asset.

### Required Repository Secrets

| Secret | Purpose | How to Create |
|--------|---------|---------------|
| `PROJECT_PAT` | Add issues to project board | Classic PAT with `repo` + `project` scopes |
| `CLAUDE_ACCESS_TOKEN` | AI issue triage | Claude OAuth token |
| `CLAUDE_REFRESH_TOKEN` | AI issue triage | Claude OAuth token |
| `CLAUDE_EXPIRES_AT` | AI issue triage | Claude OAuth expiry |
| `SECRETS_ADMIN_PAT` | Update secrets | PAT with `admin:repo` scope |

### Creating PROJECT_PAT

The `PROJECT_PAT` enables CI to automatically add issues to the project board. Fine-grained tokens don't support user projects, so a classic PAT is required.

1. Go to https://github.com/settings/tokens
2. Click **Generate new token** → **Generate new token (classic)**
3. Set:
   - **Note:** `homeassistant-emby-project-access`
   - **Expiration:** 90 days (set reminder to rotate)
4. Select scopes:
   - ☑️ `repo` - Full control of private repositories
   - ☑️ `project` - Full control of projects
5. Click **Generate token** and copy immediately
6. Add to repository: Settings → Secrets → Actions → New repository secret
   - **Name:** `PROJECT_PAT`
   - **Value:** The token

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
