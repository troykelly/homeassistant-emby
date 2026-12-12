"""Keep issue #362's post-v0.6.0 review evidence and limits visible."""

from __future__ import annotations

from pathlib import Path

REVIEW = Path(__file__).resolve().parent.parent / "docs" / "upstream-release-review.md"


def test_review_tracks_upstream_changes_without_claiming_live_acceptance() -> None:
    text = REVIEW.read_text(encoding="utf-8")
    for item in (
        "#362",
        "v0.6.0",
        "7784a8fa8a76419df53812c918c462956baee385",
        "2026.12.0",
        "4.10.2.0",
        "4.11.0.22",
        "#522",
        "#524",
        "HA 2025.11.3",
        "HA 2026.10.4",
        "99eae39c96ce8bc0758d6eba96c2dc109315dd6f",
        "Not complete",
        "No authorized playback target",
        "not a certification",
    ):
        assert item in text


def test_review_tracks_all_high_priority_backlog_items() -> None:
    text = REVIEW.read_text(encoding="utf-8")
    for issue in (340, 341, 342, 351, 323, 326, 332):
        assert f"#{issue}" in text
    assert "https://github.com/troykelly/homeassistant-emby/issues/362" in text
    assert "https://github.com/troykelly/homeassistant-emby/releases/tag/v0.9.15" in text
