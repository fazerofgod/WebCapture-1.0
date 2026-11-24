"""Cache borné d'aperçus Pillow, indépendant de Tkinter."""

from __future__ import annotations

import time
import warnings
from collections import OrderedDict
from pathlib import Path

from PIL import Image


class PreviewCache:
    """Cache utilisé par un unique worker de préparation des images."""

    def __init__(self, maximum: int = 8):
        self.maximum = maximum
        self.images: OrderedDict[tuple, Image.Image] = OrderedDict()

    def get(
        self, path: Path, width: int, height: int
    ) -> tuple[Image.Image, bool, float]:
        """Retourne l'aperçu, le statut de cache et la durée en millisecondes."""
        started = time.perf_counter()
        stat = path.stat()
        width = min(1400, max(64, width))
        height = min(1000, max(64, height))
        key = (
            str(path.resolve()),
            stat.st_mtime_ns,
            stat.st_size,
            width,
            height,
        )

        if key in self.images:
            image = self.images.pop(key)
            self.images[key] = image
            return image, True, (time.perf_counter() - started) * 1000

        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as source:
                source.thumbnail((width, height), Image.Resampling.LANCZOS)
                image = source.copy()

        self.images[key] = image
        while len(self.images) > self.maximum:
            self.images.popitem(last=False)

        return image, False, (time.perf_counter() - started) * 1000
