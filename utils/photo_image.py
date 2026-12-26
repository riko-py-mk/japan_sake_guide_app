"""
Preparation of user-uploaded sake bottle photos.

Reads the date a photo was taken from its EXIF data, then re-encodes the picture so
that nothing else from the original file (notably GPS position) is ever published.
"""
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from PIL import Image, ImageOps

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()  # iPhone photos
except ImportError:
    pass

JST = timezone(timedelta(hours=9))
EARLIEST_DATE = date(1990, 1, 1)
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 60_000_000
PHOTO_SIZE = 1280
ANALYSIS_SIZE = 2048  # small print on labels needs more detail than the page does
THUMB_SIZE = 240

_FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")
_EXIF_IFD = 0x8769
_DATE_TIME_ORIGINAL = 0x9003
_DATE_TIME_DIGITIZED = 0x9004

SEASONS = {
    "spring": {"ja": "春", "en": "spring"},
    "summer": {"ja": "夏", "en": "summer"},
    "autumn": {"ja": "秋", "en": "autumn"},
    "winter": {"ja": "冬", "en": "winter"},
}


class PhotoError(ValueError):
    """The upload cannot be used. ``code`` is ``too_large`` or ``unreadable``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class PreparedPhoto:
    photo: bytes  # JPEG without metadata
    thumb: bytes  # small square JPEG for the map
    analysis: bytes  # larger JPEG for reading the label; not stored
    taken_on: Optional[date]


def today() -> date:
    """Today's date in Japan (Streamlit Cloud servers run on UTC)."""
    return datetime.now(JST).date()


def _taken_on(image: Image.Image) -> Optional[date]:
    """Date from the camera's EXIF fields, or None if missing or implausible.

    The plain DateTime field is ignored: editing software overwrites it.
    """
    details = image.getexif().get_ifd(_EXIF_IFD)
    for tag in (_DATE_TIME_ORIGINAL, _DATE_TIME_DIGITIZED):
        try:
            taken = datetime.strptime(str(details.get(tag, ""))[:10], "%Y:%m:%d").date()
        except ValueError:
            continue
        if EARLIEST_DATE <= taken <= today():
            return taken
    return None


def _to_jpeg(image: Image.Image, quality: int = 82) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def prepare_photo(data: bytes) -> PreparedPhoto:
    """Validate an upload and return clean JPEGs plus the date it was taken."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise PhotoError("too_large")
    try:
        with Image.open(io.BytesIO(data), formats=_FORMATS) as image:
            if image.width * image.height > MAX_PIXELS:
                raise PhotoError("too_large")
            taken_on = _taken_on(image)
            upright = ImageOps.exif_transpose(image).convert("RGB")
    except PhotoError:
        raise
    except Exception as e:  # Pillow raises many types on damaged files
        raise PhotoError("unreadable") from e

    # Pixels only: a fresh image cannot carry over EXIF, GPS or comments
    clean = Image.new("RGB", upright.size)
    clean.paste(upright)
    # Square, because Google Maps stretches marker icons to the given size
    thumb = ImageOps.fit(clean, (THUMB_SIZE, THUMB_SIZE))
    clean.thumbnail((ANALYSIS_SIZE, ANALYSIS_SIZE))
    analysis = _to_jpeg(clean, quality=90)
    clean.thumbnail((PHOTO_SIZE, PHOTO_SIZE))
    return PreparedPhoto(_to_jpeg(clean), _to_jpeg(thumb), analysis, taken_on)


def season_of(day: date) -> str:
    """Season key for a date: spring is March-May, and so on."""
    return ("winter", "spring", "summer", "autumn")[day.month % 12 // 3]
