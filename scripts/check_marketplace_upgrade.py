"""Check an Emby Media release upgrade with Core's native Marketplace code."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypedDict, cast
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from aiogithubapi.models.release import GitHubReleaseModel  # type: ignore[import-untyped]
from awesomeversion import AwesomeVersion
from homeassistant.components.marketplace.const import MAX_DOWNLOAD_SIZE
from homeassistant.components.marketplace.exceptions import MarketplaceError
from homeassistant.components.marketplace.repositories.base import Repository, RepositoryManifest
from homeassistant.components.marketplace.utils.url import RemoteFile
from homeassistant.const import __version__ as CORE_VERSION

if TYPE_CHECKING:
    from homeassistant.components.marketplace.base import MarketplaceManager

REPO = "troykelly/homeassistant-emby"
DOMAIN = "embymedia"
ZIP_NAME = f"{DOMAIN}.zip"
GITHUB = "https://github.com"
FEED = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
JSON_LIMIT = 4 * 1024 * 1024
STABLE_TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
CORE_FLOOR = re.compile(r"[0-9]{4}\.(?:[1-9]|1[0-2])\.(?:0|[1-9][0-9]*)")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
type Get = Callable[[str, int], bytes]


class CheckError(Exception):
    """The public release did not pass acceptance."""


class ReleaseData(TypedDict):
    """Published release metadata, with assets validated only for the selected tag."""

    tag_name: str
    draft: bool
    prerelease: bool
    assets: object


class ReleaseAsset(TypedDict):
    """The checked public download metadata for the selected ZIP."""

    size: int
    digest: str


def public_get(url: str, limit: int) -> bytes:
    """Read a public URL anonymously, with a size limit and timeout."""
    request = Request(url, headers={"User-Agent": "embymedia-marketplace-acceptance"})
    try:
        with urlopen(request, timeout=30) as response:
            data: bytes = response.read(limit + 1)
    except HTTPError as error:
        raise CheckError(f"HTTP {error.code} for {url}") from error
    except OSError as error:
        raise CheckError(f"Public request failed for {url}") from error
    if len(data) > limit:
        raise CheckError(f"Public response exceeds {limit} bytes for {url}")
    return data


def _json(data: bytes, label: str) -> object:
    """Parse JSON and identify the input if it is malformed."""
    try:
        return json.loads(data)
    except (UnicodeError, ValueError) as error:
        raise CheckError(f"Invalid JSON in {label}") from error


def _object(data: bytes, label: str) -> dict[str, object]:
    """Require a JSON object."""
    value = _json(data, label)
    if not isinstance(value, dict):
        raise CheckError(f"Expected a JSON object in {label}")
    return value


def _release_feed(get: Get) -> list[ReleaseData]:
    """Read the public release feed in the order returned by GitHub."""
    feed = _json(get(FEED, JSON_LIMIT), "release feed")
    if not isinstance(feed, list):
        raise CheckError("Invalid public release feed")
    releases: list[ReleaseData] = []
    for item in feed:
        match item:
            case {"tag_name": str(tag), "draft": bool(draft), "prerelease": bool(prerelease)}:
                releases.append(
                    ReleaseData(
                        tag_name=tag, draft=draft, prerelease=prerelease, assets=item.get("assets")
                    )
                )
            case _:
                raise CheckError("Invalid record in public release feed")
    return releases


def _repository_manifest(data: bytes) -> RepositoryManifest:
    """Validate the project-owned fields before Core applies its compatibility rules."""
    metadata = _object(data, "tagged hacs.json")
    if metadata.get("zip_release") is not True or metadata.get("filename") != ZIP_NAME:
        raise CheckError(f"Tagged hacs.json must set zip_release to true and name {ZIP_NAME}")
    floor = metadata.get("homeassistant")
    if not isinstance(floor, str) or CORE_FLOOR.fullmatch(floor) is None:
        raise CheckError("Tagged hacs.json must declare a stable homeassistant floor (YYYY.M.P)")
    return RepositoryManifest.from_dict(metadata)


def _extracted_manifest(root: Path) -> dict[str, object]:
    """Read the integration manifest from the expected flat ZIP layout."""
    manifest = root / "manifest.json"
    if not manifest.is_file() or not (root / "__init__.py").is_file():
        raise CheckError("Missing manifest.json or __init__.py at the archive root")
    return _object(manifest.read_bytes(), "extracted manifest")


class PublicMarketplace:
    """Supply get_releases' API and download_zip_files' executor and file services."""

    version = AwesomeVersion(CORE_VERSION)
    githubapi = SimpleNamespace(repos=SimpleNamespace(releases=SimpleNamespace(list=object())))

    def __init__(self, get: Get, feed: list[ReleaseData], expected: str) -> None:
        """Keep public HTTP transport separate from the native repository."""
        self.get = get
        self.feed = feed
        self.path = f"{REPO}/releases/download/{expected}/{ZIP_NAME}"
        self.asset: ReleaseAsset | None = None
        self.hass = SimpleNamespace(async_add_executor_job=self._executor_job)

    @staticmethod
    def _executor_job[T, **P](
        job: Callable[P, T], *args: P.args, **kwargs: P.kwargs
    ) -> asyncio.Task[T]:
        """Run native filesystem work without creating a Home Assistant instance."""
        return asyncio.create_task(asyncio.to_thread(job, *args, **kwargs))

    async def async_github_api_method(self, *, method: object, repository: str) -> SimpleNamespace:
        """Pass release objects to native get_releases; keep digest metadata separately."""
        if repository != REPO:
            raise CheckError(f"Unexpected Marketplace repository: {repository}")
        if method is not self.githubapi.repos.releases.list:
            raise CheckError("Unexpected Marketplace API method for release discovery")
        return SimpleNamespace(
            data=[
                GitHubReleaseModel(
                    {
                        "tag_name": row["tag_name"],
                        "draft": row["draft"],
                        "prerelease": row["prerelease"],
                    }
                )
                for row in self.feed
            ]
        )

    def require_asset(self, expected: str) -> ReleaseAsset:
        """Require the expected public ZIP URL, size and SHA-256 metadata."""
        matches = [
            asset
            for row in self.feed
            if row["tag_name"] == expected
            and not row["draft"]
            and not row["prerelease"]
            and isinstance(assets := row["assets"], list)
            for asset in assets
            if isinstance(asset, dict) and asset.get("name") == ZIP_NAME
        ]
        if len(matches) != 1:
            raise CheckError(f"Expected exactly one {ZIP_NAME} asset on {expected}")
        asset = matches[0]
        if asset.get("browser_download_url") != f"{GITHUB}/{self.path}":
            raise CheckError(f"Unexpected public asset URL for {expected}")
        size, digest = asset.get("size"), asset.get("digest")
        if type(size) is not int or not 0 < size <= MAX_DOWNLOAD_SIZE:
            raise CheckError(f"Invalid public asset size for {expected}")
        if not isinstance(digest, str) or DIGEST.fullmatch(digest) is None:
            raise CheckError(f"Missing or invalid public asset SHA-256 for {expected}")
        self.asset = ReleaseAsset(size=size, digest=digest)
        return self.asset

    async def async_download_file(self, remote: RemoteFile) -> bytes:
        """Validate the native endpoint and path, then verify bytes before extraction."""
        if remote.endpoint != "github" or remote.path != self.path:
            raise CheckError(
                f"Marketplace requested an unexpected asset: {remote.endpoint}/{remote.path}"
            )
        if self.asset is None:
            raise CheckError("Marketplace requested the ZIP before its asset metadata was verified")
        size, digest = self.asset["size"], self.asset["digest"]
        data = await asyncio.to_thread(self.get, f"{GITHUB}/{remote.path}", size)
        if len(data) != size or f"sha256:{hashlib.sha256(data).hexdigest()}" != digest:
            raise CheckError(f"Public asset integrity check failed for {remote.path}")
        return data

    @staticmethod
    async def async_save_file(filename: str, data: bytes) -> bool:
        """Write the archive to the temporary path allocated by Core."""
        await asyncio.to_thread(Path(filename).write_bytes, data)
        return True


async def check_upgrade(installed: str, expected: str, get: Get = public_get) -> str:
    """Run native discovery, selection and ZIP download with older installed state."""
    if not all(STABLE_TAG.fullmatch(tag) for tag in (installed, expected)):
        raise CheckError("Use stable tags in vMAJOR.MINOR.PATCH format")
    if AwesomeVersion(expected[1:]) <= AwesomeVersion(installed[1:]):
        raise CheckError("The expected release must be newer than the installed release")
    feed = await asyncio.to_thread(_release_feed, get)
    transport = PublicMarketplace(get, feed, expected)
    repo = Repository(cast("MarketplaceManager", transport))
    repo.data.full_name = REPO
    repo.data.category = "integration"
    repo.data.domain = DOMAIN
    repo.data.installed = True
    repo.data.installed_version = installed

    await repo._async_update_releases()
    if installed not in repo.data.published_tags:
        raise CheckError(
            f"The installed tag {installed} is not a stable release in the recent feed"
        )
    if not repo.pending_update:
        raise CheckError(f"Marketplace found no update from {installed}")
    selected = repo.version_to_install()
    if selected != expected:
        raise CheckError(f"Marketplace expected {expected} for this check, but selected {selected}")

    raw = f"https://raw.githubusercontent.com/{REPO}/{selected}"
    metadata = await asyncio.to_thread(get, f"{raw}/hacs.json", JSON_LIMIT)
    repo.repository_manifest = _repository_manifest(metadata)
    if not repo.can_install:
        raise CheckError(
            f"Release {selected} requires Core {repo.repository_manifest.homeassistant}"
        )
    asset = transport.require_asset(selected)

    repo.ref = f"tags/{selected}"
    with TemporaryDirectory(prefix="embymedia-marketplace-") as directory:
        repo.content.path.local = directory
        await repo.download_zip_files(repo.validate)
        if not repo.validate.success:
            errors = ", ".join(
                error.translation_key or str(error) for error in repo.validate.errors
            )
            raise CheckError(f"Marketplace could not extract {ZIP_NAME}: {errors}")
        extracted = await asyncio.to_thread(_extracted_manifest, Path(directory))
    if (extracted.get("domain"), extracted.get("version")) != (DOMAIN, selected[1:]):
        raise CheckError(f"Unexpected extracted manifest domain/version for {selected}")
    tagged = await asyncio.to_thread(
        get, f"{raw}/custom_components/{DOMAIN}/manifest.json", JSON_LIMIT
    )
    if extracted != _object(tagged, "tagged integration manifest"):
        raise CheckError(f"Extracted and tagged manifest mismatch for {selected}")
    return (
        f"PASS Core {CORE_VERSION}: {REPO} {installed} -> {selected}; "
        f"{GITHUB}/{transport.path}; {asset['digest']}; extracted manifest matches tag"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the maintainer check and print its evidence or failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", required=True, help="Older installed stable tag")
    parser.add_argument("--expected", required=True, help="Expected latest stable tag")
    args = parser.parse_args(argv)
    try:
        evidence = asyncio.run(check_upgrade(args.installed, args.expected))
    except (CheckError, OSError, MarketplaceError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print(evidence)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
