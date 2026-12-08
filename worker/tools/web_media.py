"""Copy an Assets folder for the hosted Worker, applying Flask public._web_copy() rules (files > 250 kB downscaled to 1600 px).
Usage: python tools/web_media.py <source Assets dir> <output dir>   (e.g. to refresh Assets/ from full-size originals)"""
import shutil
import sys
from pathlib import Path

from PIL import Image, ImageOps

EXT = {".jpg", ".jpeg", ".png", ".webp"}
src, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
for p in src.rglob("*"):
    if not p.is_file() or p.suffix.lower() not in EXT:
        continue
    d = out / p.relative_to(src)
    d.parent.mkdir(parents=True, exist_ok=True)
    if p.stat().st_size <= 250_000:
        shutil.copy2(p, d)
        continue
    try:
        with Image.open(p) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((1600, 1600))
            if p.suffix.lower() in (".jpg", ".jpeg"):
                im.convert("RGB").save(d, "JPEG", quality=82, optimize=True, progressive=True)
            else:
                im.save(d, optimize=True)
    except Exception:
        shutil.copy2(p, d)  # same fallback as Flask: serve the original
print("media ready:", out)
