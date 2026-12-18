"""Offline acceptance checks against Core's real Marketplace repository code."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import runpy
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

from homeassistant.components.marketplace.profiles import Endpoint
from homeassistant.components.marketplace.repositories.base import Repository
from homeassistant.components.marketplace.utils.url import RemoteFile
from homeassistant.const import __version__ as CORE_VERSION

from scripts import check_marketplace_upgrade as check

OLD = "v0.9.19"
NEW = "v0.11.0"
REPO = "troykelly/homeassistant-emby"
FEED = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
RAW = f"https://raw.githubusercontent.com/{REPO}/{NEW}"
ASSET_PATH = f"{REPO}/releases/download/{NEW}/embymedia.zip"
ASSET = f"https://github.com/{ASSET_PATH}"
MANIFEST = {"domain": "embymedia", "version": "0.11.0", "name": "Emby Media"}


def archive(files: dict[str, str]) -> bytes:
    """Create the release ZIP entirely in memory."""
    buf = io.BytesIO()
    with ZipFile(buf, "w") as zipped:
        for name, data in files.items():
            zipped.writestr(name, data)
    return buf.getvalue()


class NativeUpgradeTest(unittest.TestCase):
    """Feed the native implementation scripted GitHub responses, not fake decisions."""

    def setUp(self) -> None:
        """Set up a newer draft, beta, stable target and older stable release."""
        self.files = {"manifest.json": json.dumps(MANIFEST, indent=2), "__init__.py": ""}
        self.asset: dict[str, object] = {"name": "embymedia.zip", "browser_download_url": ASSET}
        self.target: dict[str, object] = {"tag_name": NEW, "draft": False, "prerelease": False}
        self.target["assets"] = [self.asset]
        self.feed: list[dict[str, object]] = [
            {"tag_name": "v0.13.0", "draft": True, "prerelease": False},
            {"tag_name": "v0.12.0b1", "draft": False, "prerelease": True},
            self.target,
            {"tag_name": OLD, "draft": False, "prerelease": False},
        ]
        self.responses: dict[str, bytes] = {
            f"{RAW}/hacs.json": b'{"zip_release":true,"filename":"embymedia.zip","homeassistant":"2026.8.0"}',
            f"{RAW}/custom_components/embymedia/manifest.json": json.dumps(MANIFEST).encode(),
        }
        self.set_zip(archive(self.files))
        self.requests: list[str] = []

    def set_zip(self, content: bytes) -> None:
        """Publish the asset bytes and matching metadata in the fixture."""
        self.responses[ASSET] = content
        self.asset["size"] = len(content)
        self.asset["digest"] = f"sha256:{hashlib.sha256(content).hexdigest()}"

    def get(self, url: str, limit: int) -> bytes:
        """Return data without network access and record the requested URL."""
        self.requests.append(url)
        return self.responses[url]

    def verify(
        self, installed: str = OLD, expected: str = NEW, *, feed: bytes | None = None
    ) -> str:
        """Run discovery and extraction with the offline HTTP transport."""
        self.responses[FEED] = json.dumps(self.feed).encode() if feed is None else feed
        return asyncio.run(check.check_upgrade(installed, expected, self.get))

    def test_upgrade(self) -> None:
        """Select only the stable version, use the native path and clean up scratch."""
        with TemporaryDirectory() as scratch, patch("tempfile.tempdir", scratch):
            evidence = self.verify()
            self.assertEqual(list(Path(scratch).iterdir()), [])
        self.assertIn(f"Core {CORE_VERSION}", evidence)
        self.assertIn(f"{OLD} -> {NEW}", evidence)
        self.assertIn(str(self.asset["digest"]), evidence)
        self.assertEqual(
            self.requests,
            [FEED, f"{RAW}/hacs.json", ASSET, f"{RAW}/custom_components/embymedia/manifest.json"],
        )

    def test_invalid_tag(self) -> None:
        """Reject non-stable and non-release-shaped tags without making requests."""
        with self.assertRaisesRegex(check.CheckError, "stable tags"):
            self.verify(expected="../../other")
        self.assertEqual(self.requests, [])

    def test_missing_installed_release(self) -> None:
        """Require a real old stable release in the feed."""
        self.feed.pop()
        with self.assertRaisesRegex(check.CheckError, "installed tag"):
            self.verify()

    def test_no_newer_release(self) -> None:
        """Detect that native Marketplace has no newer release for this install."""
        with self.assertRaisesRegex(check.CheckError, "no update"):
            self.verify(installed=NEW, expected="v0.12.0")

    def test_non_forward_version(self) -> None:
        """Reject equal or reversed tags independently of native update semantics."""
        for installed, expected in ((NEW, NEW), (NEW, OLD)):
            with self.subTest(installed=installed, expected=expected):
                with self.assertRaisesRegex(check.CheckError, "newer than"):
                    self.verify(installed=installed, expected=expected)
                self.assertEqual(self.requests, [])

    def test_wrong_selected_release(self) -> None:
        """Do not accept a different version when maintainers expect a specific tag."""
        with self.assertRaisesRegex(check.CheckError, "expected v0.12.0.*v0.11.0"):
            self.verify(expected="v0.12.0")

    def test_invalid_feed(self) -> None:
        """Reject bad feed shapes before using them as release metadata."""
        for payload in (
            b"{}",
            b"[1]",
            b'[{"tag_name":4}]',
            b"not JSON",
            b'[{"tag_name":"v1.0.0","draft":0,"prerelease":false}]',
            b'[{"tag_name":"v1.0.0","draft":false,"prerelease":"false"}]',
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(check.CheckError, "feed"):
                self.verify(feed=payload)

    def test_bad_repository_manifest(self) -> None:
        """Require ZIP metadata and compatibility with this Core version."""
        url = f"{RAW}/hacs.json"
        for payload, message in (
            (b"[]", "hacs.json"),
            (b'{"zip_release":false,"filename":"embymedia.zip"}', "embymedia.zip"),
            (b'{"zip_release":true,"filename":"other.zip"}', "embymedia.zip"),
            (
                b'{"zip_release":"true","filename":"embymedia.zip","homeassistant":"2026.8.0"}',
                "zip_release",
            ),
            (b'{"zip_release":true,"filename":123,"homeassistant":"2026.8.0"}', "embymedia.zip"),
            (b'{"zip_release":true,"filename":"embymedia.zip"}', "homeassistant"),
            (
                b'{"zip_release":true,"filename":"embymedia.zip","homeassistant":null}',
                "homeassistant",
            ),
            (
                b'{"zip_release":true,"filename":"embymedia.zip","homeassistant":"not a version"}',
                "homeassistant",
            ),
            (
                b'{"zip_release":true,"filename":"embymedia.zip","homeassistant":"2099.1.0"}',
                "requires Core",
            ),
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(check.CheckError, message):
                self.responses[url] = payload
                self.verify()
            self.assertNotIn(ASSET, self.requests)

    def test_unexpected_native_release_request(self) -> None:
        """A changed native discovery request must not receive the scripted feed."""
        native = Repository.get_releases

        async def request(repo: Repository, prerelease: bool, returnlimit: int) -> object:
            if wrong_repository:
                repo.data.full_name = "other/repository"
                return await native(repo, prerelease=prerelease, returnlimit=returnlimit)
            response = await repo.marketplace.async_github_api_method(
                method=object(), repository=REPO
            )
            return response.data

        for wrong_repository, message in ((True, "repository"), (False, "API method")):
            with (
                self.subTest(wrong_repository=wrong_repository),
                patch.object(Repository, "get_releases", request),
                self.assertRaisesRegex(check.CheckError, message),
            ):
                self.verify()
        self.assertNotIn(ASSET, self.requests)

    def test_premature_native_download(self) -> None:
        """Reject an otherwise correct request before asset metadata is checked."""

        async def request(repo: Repository) -> None:
            await repo.marketplace.async_download_file(RemoteFile(Endpoint.GITHUB, ASSET_PATH))

        with (
            patch.object(Repository, "_async_update_releases", request),
            self.assertRaisesRegex(check.CheckError, "before its asset metadata"),
        ):
            self.verify()
        self.assertNotIn(ASSET, self.requests)

    def test_missing_or_ambiguous_asset(self) -> None:
        """Require exactly one published asset of the declared name."""
        for assets in ([], None, [self.asset, self.asset]):
            with self.subTest(assets=assets), self.assertRaisesRegex(check.CheckError, "asset"):
                self.target["assets"] = assets
                self.verify()

    def test_bad_asset_metadata(self) -> None:
        """Fail before download if the URL, size or SHA-256 metadata is invalid."""
        for key, value in (
            ("browser_download_url", "https://example.com/embymedia.zip"),
            ("size", -1),
            ("size", 10**10),
            ("size", True),
            ("digest", None),
            ("digest", "sha256:123"),
        ):
            with (
                self.subTest(key=key, value=value),
                patch.dict(self.asset, {key: value}),
                self.assertRaisesRegex(check.CheckError, "asset"),
            ):
                self.verify()
            self.assertNotIn(ASSET, self.requests)

    def test_unexpected_native_remote(self) -> None:
        """Reject an incorrect endpoint or download path before the HTTP dispatch."""
        for remote in (
            RemoteFile(Endpoint.RAW, ASSET_PATH),
            RemoteFile(Endpoint.GITHUB, "wrong/path"),
        ):
            with (
                self.subTest(remote=remote),
                patch(
                    "homeassistant.components.marketplace.repositories.base.github_release_asset",
                    return_value=remote,
                ),
                self.assertRaisesRegex(check.CheckError, "Marketplace requested"),
            ):
                self.verify()
        self.assertNotIn(ASSET, self.requests)

    def test_bad_asset_content(self) -> None:
        """Detect both size and digest disagreement before extraction."""
        content = self.responses[ASSET]
        for bad in (content + b"!", b"!" * len(content)):
            with self.subTest(size=len(bad)), self.assertRaisesRegex(check.CheckError, "integrity"):
                self.responses[ASSET] = bad
                self.verify()

    def test_invalid_archive(self) -> None:
        """Reject invalid ZIPs and an archive member outside the extraction directory."""
        for payload in (b"not a ZIP", archive({**self.files, "../outside.txt": "unsafe"})):
            with (
                self.subTest(payload=payload[:10]),
                TemporaryDirectory() as scratch,
                patch("tempfile.tempdir", scratch),
            ):
                self.set_zip(payload)
                with self.assertRaisesRegex(check.CheckError, "extract"):
                    self.verify()
                self.assertEqual(list(Path(scratch).iterdir()), [])

    def test_bad_package(self) -> None:
        """Require a flat integration ZIP with the exact tagged manifest."""
        for files, message in (
            ({"inner/manifest.json": "{}"}, "archive root"),
            ({"manifest.json": "{}"}, "archive root"),
            ({**self.files, "manifest.json": "[]"}, "extracted manifest"),
            (
                {**self.files, "manifest.json": '{"domain":"embymedia","version":"0.11.0"}'},
                "manifest mismatch",
            ),
            (
                {**self.files, "manifest.json": '{"domain":"other","version":"0.11.0"}'},
                "domain/version",
            ),
            (
                {**self.files, "manifest.json": '{"domain":"embymedia","version":"0.9.19"}'},
                "domain/version",
            ),
        ):
            with self.subTest(files=files), self.assertRaisesRegex(check.CheckError, message):
                self.set_zip(archive(files))
                self.verify()


class PublicTransportTest(unittest.TestCase):
    """Check public HTTP limits and CLI status without using the network."""

    def test_public_read(self) -> None:
        """Read a bounded response without an Authorization header."""
        with patch.object(check, "urlopen", return_value=io.BytesIO(b"abc")) as request:
            self.assertEqual(check.public_get(FEED, 3), b"abc")
            self.assertEqual(request.call_args.args[0].full_url, FEED)
            self.assertFalse(request.call_args.args[0].has_header("Authorization"))

    def test_public_read_errors(self) -> None:
        """Report a bounded read failure or a public transport failure."""
        with (
            patch.object(check, "urlopen", return_value=io.BytesIO(b"abcd")),
            self.assertRaisesRegex(check.CheckError, "exceeds"),
        ):
            check.public_get(FEED, 3)
        for error, message in (
            (HTTPError(FEED, 403, "forbidden", Message(), None), "HTTP 403"),
            (URLError("offline"), "request failed"),
        ):
            with (
                self.subTest(error=error),
                patch.object(check, "urlopen", side_effect=error),
                self.assertRaisesRegex(check.CheckError, message),
            ):
                check.public_get(FEED, 3)

    def test_cli(self) -> None:
        """Return printable evidence for success and a nonzero error status otherwise."""
        args = ["--installed", OLD, "--expected", NEW]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), patch.object(check, "check_upgrade", return_value="PASS"):
            self.assertEqual(check.main(args), 0)
        self.assertEqual(out.getvalue(), "PASS\n")
        with (
            redirect_stderr(err),
            patch.object(check, "check_upgrade", side_effect=check.CheckError("test failure")),
        ):
            self.assertEqual(check.main(args), 1)
        self.assertIn("test failure", err.getvalue())

    def test_script_entry_point(self) -> None:
        """Propagate an actual CLI error as the process exit status."""
        script = str(Path(check.__file__).resolve())
        with (
            patch.object(sys, "argv", [script]),
            patch.object(argparse.ArgumentParser, "parse_args", side_effect=SystemExit(2)),
            self.assertRaises(SystemExit) as error,
        ):
            runpy.run_path(script, run_name="__main__")
        self.assertEqual(error.exception.code, 2)
