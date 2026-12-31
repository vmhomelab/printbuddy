"""A tiny model picture for the Live Activity, small enough to travel inside the push itself.

A Live Activity cannot load images, and APNs allows 4 KB per push, so the lock screen picture is a
few-dozen-pixel JPEG, base64 in the content state's ``imageName`` field (prefixed ``b64:``, which the
widget in the app turns back into an image).
"""

from __future__ import annotations

import base64
import io
import logging

logger = logging.getLogger(__name__)

PICTURE_PREFIX = "b64:"
# Largest base64 text the picture may take: the start push carries attributes and an alert too, and the whole
# push has to stay below APNs' 4096 bytes.
MAX_PICTURE_B64 = 2400
# (edge in pixels, JPEG quality): tried in turn until the base64 text fits
_STEPS = ((72, 62), (64, 58), (56, 52), (48, 46), (40, 40))
_BACKGROUND = (29, 35, 44)  # the picture's backdrop where the plate image is transparent


def shrink_to_b64(image_bytes: bytes, max_chars: int = MAX_PICTURE_B64) -> str | None:
    """Square-crop the middle of the picture, shrink it, and return it as base64 JPEG text (None if it cannot be made)."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as source:
            image = source.convert("RGBA")
        backdrop = Image.new("RGBA", image.size, _BACKGROUND + (255,))
        rgb = Image.alpha_composite(backdrop, image).convert("RGB")
        side = min(rgb.size)
        left, top = (rgb.width - side) // 2, (rgb.height - side) // 2
        square = rgb.crop((left, top, left + side, top + side))
        for edge, quality in _STEPS:
            out = io.BytesIO()
            square.resize((edge, edge), Image.Resampling.LANCZOS).save(out, "JPEG", quality=quality, optimize=True)
            text = base64.b64encode(out.getvalue()).decode("ascii")
            if len(text) <= max_chars:
                return text
    except Exception:
        logger.debug("Could not make a Live Activity picture", exc_info=True)
    return None
