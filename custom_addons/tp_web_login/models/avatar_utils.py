"""Strict backend avatar validation & normalization (Pillow decode, EXIF orientation, SVG/executable block)."""
import base64
import binascii
import re
import warnings
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from odoo.exceptions import ValidationError

MAX_AVATAR_BYTES = 5 * 1024 * 1024  # 5 MiB upload cap
MAX_AVATAR_B64_CHARS = 7_200_000
MAX_AVATAR_PIXELS = 40_000_000
AVATAR_MAX_DIM = 1024
ALLOWED_PIL_FORMATS = frozenset({'JPEG', 'PNG', 'GIF', 'WEBP'})

_GENERATED_ODOO_SVG_RE = re.compile(
    rb'<\?xml version="1\.0" encoding="UTF-8" \?><svg height="180" width="180" '
    rb'xmlns="http://www\.w3\.org/2000/svg" xmlns:xlink="http://www\.w3\.org/1999/xlink">'
    rb'<rect fill="#[0-9A-Fa-f]{6}" height="180" width="180"/>'
    rb'<text fill="#ffffff" font-size="96" text-anchor="middle" x="90" y="125" '
    rb'font-family="sans-serif">.+</text></svg>',
)

_FORBIDDEN_PREFIXES = (
    b'<svg',
    b'<?xml',
    b'<!doctype',
    b'<html',
    b'<script',
    b'<iframe',
    b'<object',
    b'mz',
    b'\x7felf',
    b'#!',
    b'<?php',
)


def is_odoo_generated_svg(raw_bytes):
    """Return True only when raw_bytes exactly matches Odoo's built-in 180x180 monogram SVG."""
    return bool(raw_bytes) and bool(_GENERATED_ODOO_SVG_RE.fullmatch(bytes(raw_bytes)))


def _decode_avatar_raw(env, value):
    if value in (False, None, ''):
        return None
    if hasattr(value, 'to_base64'):
        value = value.to_base64()
    if isinstance(value, (bytes, bytearray)):
        try:
            text = bytes(value).decode('ascii')
        except UnicodeDecodeError as exc:
            raise ValidationError(env._('Dữ liệu ảnh đại diện không hợp lệ.')) from exc
    elif isinstance(value, str):
        text = value
    else:
        raise ValidationError(env._('Định dạng ảnh đại diện không hợp lệ.'))

    payload = text.split(',', 1)[1] if text.startswith('data:') and ',' in text else text
    payload = ''.join(payload.split())
    if not payload:
        return None
    if len(payload) > MAX_AVATAR_B64_CHARS:
        raise ValidationError(env._('Ảnh đại diện vượt quá giới hạn 5 MB.'))
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError(env._('Dữ liệu ảnh đại diện không hợp lệ.')) from exc
    if not raw:
        return None
    if len(raw) > MAX_AVATAR_BYTES:
        raise ValidationError(env._('Ảnh đại diện vượt quá giới hạn 5 MB.'))
    return raw


def _is_valid_raster_magic(raw):
    return bool(
        raw.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF87a', b'GIF89a'))
        or (len(raw) >= 12 and raw.startswith(b'RIFF') and raw[8:12] == b'WEBP')
    )


def validate_and_normalize_avatar(env, value, *, allow_odoo_generated_svg=False):
    """Validate raster avatar payload, normalize EXIF orientation, strip metadata/scripts.

    Rejects SVG, HTML/script, executables, corrupted files, decompression bombs and files > 5 MB.
    Returns clean ASCII base64 string or ``False`` when clearing the avatar.
    """
    raw = _decode_avatar_raw(env, value)
    if raw is None:
        return False

    if allow_odoo_generated_svg and is_odoo_generated_svg(raw):
        return base64.b64encode(raw).decode('ascii')

    head = raw[:256].lstrip().lower()
    if any(head.startswith(prefix) for prefix in _FORBIDDEN_PREFIXES) or b'<svg' in head or b'<script' in head:
        raise ValidationError(env._('Không hỗ trợ tệp SVG hoặc nội dung thực thi làm ảnh đại diện. Vui lòng chọn ảnh PNG, JPG, GIF hoặc WebP.'))

    if not _is_valid_raster_magic(raw):
        raise ValidationError(env._('Chỉ hỗ trợ ảnh PNG, JPG, GIF hoặc WebP.'))

    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw)) as probe:
                fmt = (probe.format or '').upper()
                if fmt not in ALLOWED_PIL_FORMATS:
                    raise ValidationError(env._('Chỉ hỗ trợ ảnh PNG, JPG, GIF hoặc WebP.'))
                w, h = probe.size
                if w <= 0 or h <= 0 or (w * h) > MAX_AVATAR_PIXELS:
                    raise ValidationError(env._('Kích thước ảnh không hợp lệ hoặc quá lớn.'))
                probe.verify()

            with Image.open(BytesIO(raw)) as img:
                if getattr(img, 'is_animated', False):
                    img.seek(0)
                img.load()
                img = ImageOps.exif_transpose(img)
                w, h = img.size
                if w <= 0 or h <= 0 or (w * h) > MAX_AVATAR_PIXELS:
                    raise ValidationError(env._('Kích thước ảnh không hợp lệ hoặc quá lớn.'))
                if max(w, h) > AVATAR_MAX_DIM:
                    img.thumbnail((AVATAR_MAX_DIM, AVATAR_MAX_DIM), Image.Resampling.LANCZOS)

                out = BytesIO()
                # Preserve tiny PNG fixtures losslessly; re-encode all normal photos as clean stripped JPEG
                # so EXIF/GPS/comments/trailing payloads are removed and storage stays compact.
                if fmt == 'PNG' and max(img.size) <= 64:
                    clean = img.convert('RGBA') if img.mode not in ('RGB', 'RGBA') else img
                    clean.save(out, format='PNG', optimize=True)
                else:
                    if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                        rgba = img.convert('RGBA')
                        bg = Image.new('RGB', rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.getchannel('A'))
                        rgb = bg
                    else:
                        rgb = img.convert('RGB')
                    rgb.save(out, format='JPEG', quality=88, optimize=True, subsampling=0)
                cleaned_bytes = out.getvalue()
    except ValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, ValueError, SyntaxError) as exc:
        raise ValidationError(env._('Không thể đọc tệp ảnh này. Tệp có thể bị hỏng hoặc không đúng định dạng ảnh.')) from exc

    if not cleaned_bytes or len(cleaned_bytes) > MAX_AVATAR_BYTES:
        raise ValidationError(env._('Ảnh đại diện sau xử lý vượt quá giới hạn 5 MB.'))
    return base64.b64encode(cleaned_bytes).decode('ascii')
