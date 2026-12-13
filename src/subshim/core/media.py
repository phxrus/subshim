from __future__ import annotations


def guess_image_content_type(data: bytes) -> str:
    """Determine the image MIME type from its signature (magic bytes).

    Returns:
        The MIME type, or ``application/octet-stream`` if the signature is unknown.
    """
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"
