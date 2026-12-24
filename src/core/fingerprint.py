from __future__ import annotations

import hashlib
import io
import logging
from dataclasses import dataclass

import imagehash
import pymupdf
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

# Guard against huge image decompression bombs while keeping invoice readability
Image.MAX_IMAGE_PIXELS = 25_000_000


@dataclass(frozen=True)
class DocumentFingerprint:
    """Immutable container for exact SHA-256 and 64-bit visual perceptual hash."""

    file_sha256: str
    visual_phash_bits: str | None  # 64-char '0'/'1' string for PostgreSQL BIT(64)


def _phash_to_bitstring(phash_obj: imagehash.ImageHash) -> str:
    """Flattens an 8x8 ImageHash boolean matrix into a 64-character '0'/'1' bit string."""
    bits = "".join("1" if bit else "0" for bit in phash_obj.hash.flatten())
    return bits.zfill(64)[:64]


def _extract_pil_image(
    file_bytes: bytes,
    mime_type: str | None = None,
) -> Image.Image | None:
    """Loads an image or renders page 1 of a PDF into a PIL Image."""
    is_pdf = (mime_type and "pdf" in mime_type.lower()) or file_bytes.startswith(b"%PDF")

    if is_pdf:
        with pymupdf.open(stream=file_bytes, filetype="pdf") as doc:
            if doc.page_count == 0:
                return None
            page = doc.load_page(0)
            pix = page.get_pixmap(dpi=150)
            png_bytes = pix.tobytes("png")
            with Image.open(io.BytesIO(png_bytes)) as rendered_img:
                return rendered_img.copy()

    with Image.open(io.BytesIO(file_bytes)) as img:
        return img.copy()


def compute_document_fingerprint(
    file_bytes: bytes,
    mime_type: str | None = None,
) -> DocumentFingerprint:
    """
    Computes:
    1. Exact SHA-256 hex digest (64 chars)
    2. EXIF-normalized 64-bit perceptual hash ('0'/'1' string) for visual similarity lookup
    """
    if not file_bytes:
        raise ValueError("Cannot compute fingerprint of empty file bytes.")

    sha256_hex = hashlib.sha256(file_bytes).hexdigest()
    visual_bits: str | None = None

    try:
        img = _extract_pil_image(file_bytes, mime_type=mime_type)
        if img is not None:
            with img:
                normalized = ImageOps.exif_transpose(img).convert("RGB")
                phash_val = imagehash.phash(normalized, hash_size=8)
                visual_bits = _phash_to_bitstring(phash_val)
    except Exception as exc:
        logger.warning(
            "Visual pHash computation skipped (falling back to SHA-256 only): %s",
            type(exc).__name__,
        )

    return DocumentFingerprint(
        file_sha256=sha256_hex,
        visual_phash_bits=visual_bits,
    )


def hamming_distance_bits(bits_a: str | None, bits_b: str | None) -> int | None:
    """Computes Hamming distance between two 64-char '0'/'1' bit strings."""
    if not bits_a or not bits_b or len(bits_a) != 64 or len(bits_b) != 64:
        return None
    if not (set(bits_a) <= {"0", "1"} and set(bits_b) <= {"0", "1"}):
        return None
    return sum(ch1 != ch2 for ch1, ch2 in zip(bits_a, bits_b))