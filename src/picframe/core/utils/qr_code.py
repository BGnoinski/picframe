"""
QR Code Utilities.

This module turns text, such as the frame's upload address, into a QR code
module matrix that an overlay plugin can draw without a QR library of its own.
"""

import segno


def qr_matrix(text: str) -> list[str]:
    """
    Encode text as a QR code module matrix.

    Args:
        text: The text to encode, e.g. a URL.

    Returns:
        list[str]: One string per row, "1" for a dark module and "0" for a
                   light one. The quiet zone is not included.

    Raises:
        ValueError: If the text does not fit in a QR code.
    """
    qrcode = segno.make_qr(text, error="m")
    return [
        "".join("1" if module else "0" for module in row) for row in qrcode.matrix_iter(border=0)
    ]
