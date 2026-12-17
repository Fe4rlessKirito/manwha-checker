"""Compose a wide hub banner from several panel image URLs (Pillow)."""

from __future__ import annotations

import hashlib
import io
import logging
from pathlib import Path

import httpx
from PIL import Image, ImageOps

log = logging.getLogger("mangarecap.banner")

BANNER_W = 1280
BANNER_H = 512
MAX_PANELS = 6
PAD_COLOR = (19, 17, 26)


async def compose_banner(
    panel_urls: list[str],
    out_dir: Path,
    name: str,
    width: int = BANNER_W,
    height: int = BANNER_H,
) -> Path:
    """Fetch panel images, center-crop them into equal cells and stitch them into one wide PNG.

    Cached by hash of the URL list: the composed file is reused until the panels change.
    """
    urls = [
        u.strip()
        for u in panel_urls
        if isinstance(u, str) and u.strip().startswith(("http://", "https://"))
    ][:MAX_PANELS]
    if not urls:
        raise ValueError("banner_panels needs at least one http(s) image URL")

    out_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(f"{width}x{height}\n".encode() + "\n".join(urls).encode()).hexdigest()[:12]
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in name).strip("-") or "series"
    out = out_dir / f"{safe}-{digest}.png"
    if out.exists():
        return out

    images: list[Image.Image] = []
    headers = {"User-Agent": "Mozilla/5.0 (MangaRecap banner composer)"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=30) as client:
        for url in urls:
            resp = await client.get(url)
            resp.raise_for_status()
            img = Image.open(io.BytesIO(resp.content))
            img.load()
            images.append(img.convert("RGB"))

    k = len(images)
    base, extra = divmod(width, k)
    widths = [base + (1 if i < extra else 0) for i in range(k)]
    canvas = Image.new("RGB", (width, height), PAD_COLOR)
    x = 0
    for img, w in zip(images, widths):
        fitted = ImageOps.fit(img, (w, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))
        canvas.paste(fitted, (x, 0))
        x += w
    canvas.save(out, "PNG", optimize=True)

    for old in out_dir.glob(f"{safe}-*.png"):
        if old.resolve() != out.resolve():
            try:
                old.unlink()
            except OSError:
                pass
    log.info("Composed banner %s from %d panel(s)", out.name, k)
    return out
