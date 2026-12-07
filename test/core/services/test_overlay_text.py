"""Tests for the caption text helpers."""

import pytest

from picframe.core.services.overlay_text import who_from_filename


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("Ben Gnoinski - IMG2096.jpeg", "Ben Gnoinski"),
        ("/home/picframe/Pictures/uploads/Amanda Kerr - IMG2317.jpeg", "Amanda Kerr"),
        ("Mel Ryane - 81701368377DE3A3CF0-2D4E-4774-A0DD-FEC5524AA479.jpeg", "Mel Ryane"),
        ("Joanne McCreary - trip - day 2 - beach.jpg", "Joanne McCreary"),
        ("  Fraser Sim   - 20261126165559.jpg", "Fraser Sim"),
        ("C:\\uploads\\David Cribb - IMG0756.jpeg", "David Cribb"),
    ],
)
def test_who_is_the_part_before_the_first_separator(filename: str, expected: str) -> None:
    assert who_from_filename(filename) == expected


@pytest.mark.parametrize(
    "filename",
    [
        "IMG2096.jpeg",
        "2026-11-26-beach.jpg",
        "Ben-IMG2096.jpeg",
        " - IMG2096.jpeg",
        "/home/picframe/Some Name - folder/IMG2096.jpeg",
        "",
        None,
    ],
)
def test_who_is_empty_without_a_sender(filename: object) -> None:
    assert who_from_filename(filename) == ""
