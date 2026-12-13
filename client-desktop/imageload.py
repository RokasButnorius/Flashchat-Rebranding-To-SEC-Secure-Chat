"""
client-desktop/imageload.py

Reads any picture format the user throws at the profile-picture picker and
turns it into a small JPEG (max 512 px, white background for transparency).

Qt handles most formats (PNG, JPEG, WebP, GIF, BMP, TIFF, ICO, SVG...).
AVIF is not in Qt's image plugins, so there's a Pillow fallback; Pillow also
covers WebP/HEIC etc. HEIC/HEIF additionally needs the optional
`pillow-heif` package, which is used automatically when installed.
"""

import io
from pathlib import Path

MAX_DIMENSION = 512
JPEG_QUALITY = 88

# What the file picker offers. The actual decoder support is detected below.
IMAGE_FILTER = (
    "Images (*.png *.jpg *.jpeg *.jfif *.webp *.avif *.heic *.heif *.gif "
    "*.bmp *.tif *.tiff *.ico *.svg *.tga);;All files (*)"
)

# Optional: HEIC/HEIF support (iPhone photos).
HEIF_READY = False
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_READY = True
except Exception:
    pass


def _encode_with_qt(path: Path) -> bytes | None:
    try:
        from PySide6.QtCore import QBuffer, QIODevice, Qt
        from PySide6.QtGui import QColor, QImage, QImageReader, QPainter
    except Exception:
        return None

    try:
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)  # honour EXIF rotation
        img = reader.read()
        if img.isNull():
            return None
        if img.width() > MAX_DIMENSION or img.height() > MAX_DIMENSION:
            img = img.scaled(MAX_DIMENSION, MAX_DIMENSION,
                             Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if img.hasAlphaChannel():
            flat = QImage(img.size(), QImage.Format_RGB32)
            flat.fill(QColor("white"))
            painter = QPainter(flat)
            painter.drawImage(0, 0, img)
            painter.end()
            img = flat
        else:
            img = img.convertToFormat(QImage.Format_RGB32)
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        ok = img.save(buf, "JPEG", JPEG_QUALITY)
        data = bytes(buf.data())
        buf.close()
        return data if ok and data else None
    except Exception as e:
        print(f"[imageload] Qt couldn't read {path}: {e}")
        return None


def _encode_with_pillow(path: Path) -> bytes | None:
    try:
        from PIL import Image, ImageOps
    except Exception:
        return None

    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                im = im.convert("RGBA")
                background = Image.new("RGB", im.size, (255, 255, 255))
                background.paste(im, mask=im.split()[-1])
                im = background
            else:
                im = im.convert("RGB")
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            return out.getvalue()
    except Exception as e:
        print(f"[imageload] Pillow couldn't read {path}: {e}")
        return None


def load_avatar_bytes(path: str | Path) -> bytes:
    """Load any supported picture and return compact JPEG bytes.

    Raises ValueError when neither backend can read the file.
    """
    path = Path(path)
    data = _encode_with_qt(path)
    if data:
        return data
    data = _encode_with_pillow(path)
    if data:
        return data
    raise ValueError(f"unsupported image: {path.name}")
