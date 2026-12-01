"""Tests for the QR code helper."""

import pytest

from picframe.core.utils.qr_code import qr_matrix


def test_qr_matrix_is_square_rows_of_modules() -> None:
    rows = qr_matrix("http://192.168.1.42:9000/upload")

    assert len(rows) >= 21
    assert all(len(row) == len(rows) for row in rows)
    assert set("".join(rows)) == {"0", "1"}


def test_qr_matrix_has_finder_patterns_without_quiet_zone() -> None:
    rows = qr_matrix("http://192.168.1.42:9000/upload")
    size = len(rows)

    # Finder patterns sit in three corners; their top edge is seven dark modules.
    assert rows[0][:7] == "1111111"
    assert rows[0][size - 7 :] == "1111111"
    assert rows[size - 7][:7] == "1111111"
    assert rows[1][:7] == "1000001"


def test_qr_matrix_is_deterministic() -> None:
    assert qr_matrix("http://picframe.local/upload") == qr_matrix("http://picframe.local/upload")


def test_qr_matrix_rejects_text_that_does_not_fit() -> None:
    with pytest.raises(ValueError):
        qr_matrix("x" * 5000)
