"""Optimisation JPEG pour le Web (module autonome, Pillow uniquement).

Trois opérations distinctes :

* ``optimize_jpeg``       : recompresse un JPEG *existant* (jamais de conversion
  depuis un autre format, jamais de redimensionnement).
* ``jpeg_derivative``     : crée une copie dérivée JPG depuis un PNG/JPG
  (l'original reste intact ; fond blanc pour la transparence).
* ``thumbnail_derivative``: vignette JPG (redimensionnement explicite).
* ``tile_derivatives``    : image complète découpée en tranches JPG.

Choix techniques
----------------
* Qualité : 60-95, défaut 75 (``ValueError`` hors plage).
* ``optimize=True`` et ``progressive=True`` systématiques.
* Sous-échantillonnage chroma : défaut ``subsampling=0`` (4:4:4). Compromis :
  4:4:4 évite halos et couleurs baveuses autour du texte des captures d'écran,
  au prix d'un fichier un peu plus lourd (~10-30 %) que 4:2:0 (``subsampling=2``).
* Métadonnées : le profil ICC est conservé ; EXIF, GPS, commentaires, XMP et
  miniatures intégrées sont supprimés (on ne passe jamais ``exif=``).
  L'orientation EXIF est appliquée aux pixels (``ImageOps.exif_transpose``)
  AVANT la suppression de l'EXIF, pour que le rendu reste correct.
* Sécurité : nombre de pixels maximal configurable (``max_pixels``), erreurs
  de type « decompression bomb » converties en ``failed`` ; si ``root`` est
  fourni, tout fichier dont le chemin résolu (liens symboliques suivis) sort de
  ``root`` est refusé.
* Écritures atomiques (fichier temporaire dans le dossier cible + os.replace).
"""
from __future__ import annotations

import io
import os
import shutil
import tempfile
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Union

from PIL import Image, ImageOps

PathLike = Union[str, "os.PathLike[str]"]

MIN_QUALITY = 60
MAX_QUALITY = 95
DEFAULT_QUALITY = 75
DEFAULT_SUBSAMPLING = 0
DEFAULT_MIN_GAIN = 0.05
DEFAULT_MAX_PIXELS = 175_000_000  # sous le plafond dur de Pillow (~179 Mpx)

OPTIMIZED = "optimized"
SKIPPED = "skipped"
FAILED = "failed"

REASON_NOT_JPEG = "ignoré : format non JPEG"
REASON_NO_GAIN = "ignoré : pas de gain"
REASON_SMALL_GAIN = "ignoré : gain non significatif"


@dataclass
class OptimizeResult:
    source: str
    destination: Optional[str]
    status: str  # optimized | skipped | failed
    reason: str = ""
    bytes_before: int = 0
    bytes_after: int = 0
    quality: int = DEFAULT_QUALITY


# --------------------------------------------------------------------------
# Utilitaires internes
# --------------------------------------------------------------------------
def check_quality(quality: int) -> int:
    if isinstance(quality, bool) or not isinstance(quality, int) \
            or not MIN_QUALITY <= quality <= MAX_QUALITY:
        raise ValueError(
            f"qualité {quality!r} hors plage ({MIN_QUALITY}-{MAX_QUALITY})")
    return quality


def _same_path(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return os.path.abspath(a) == os.path.abspath(b)


def _check_root(src: Path, root: Optional[PathLike]) -> None:
    if root is None:
        return
    real, base = src.resolve(), Path(root).resolve()
    if real != base and base not in real.parents:
        raise PermissionError("chemin hors du dossier racine (lien symbolique ?)")


def _atomic_write(dst: Path, data: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".part", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_copy(src: Path, dst: Path) -> None:
    _atomic_write(dst, src.read_bytes())


def _open_checked(src: Path, max_pixels: int, root: Optional[PathLike]) -> Image.Image:
    """Ouvre l'image (non décodée) après contrôles de sécurité."""
    _check_root(src, root)
    # La limite explicite `max_pixels` fait foi : l'avertissement de Pillow
    # (≈ 89 Mpx) est ignoré ici car il refusait à tort des captures longues
    # produites par l'application. Le plafond dur de Pillow
    # (DecompressionBombError à 2 × MAX_IMAGE_PIXELS) reste actif.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        img = Image.open(src)
    if img.width * img.height > max_pixels:
        img.close()
        raise Image.DecompressionBombError(
            f"image trop grande ({img.width}x{img.height} > {max_pixels} pixels)")
    return img


def _to_jpeg_mode(img: Image.Image, flatten: bool) -> Image.Image:
    """Convertit en mode encodable JPEG (L, RGB, CMYK)."""
    if img.mode in ("L", "RGB", "CMYK"):
        return img
    has_alpha = img.mode in ("RGBA", "LA", "PA", "RGBa", "La") or (
        img.mode == "P" and "transparency" in img.info)
    if has_alpha and flatten:
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def _encode(img: Image.Image, quality: int, subsampling: int,
            icc: Optional[bytes]) -> bytes:
    buf = io.BytesIO()
    kw = dict(format="JPEG", quality=quality, optimize=True, progressive=True,
              comment=b"")
    if img.mode == "RGB":
        kw["subsampling"] = subsampling
    if icc:
        kw["icc_profile"] = icc
    img.save(buf, **kw)  # pas d'exif=, pas de xmp= : métadonnées supprimées
    return buf.getvalue()


def _prepare(img: Image.Image, flatten: bool):
    """Retourne (image prête à encoder, profil ICC) ; orientation appliquée."""
    icc = img.info.get("icc_profile")
    img.load()
    img = ImageOps.exif_transpose(img)  # AVANT suppression de l'EXIF
    return _to_jpeg_mode(img, flatten), icc


def _fail(src, exc, before=0, quality=DEFAULT_QUALITY) -> OptimizeResult:
    return OptimizeResult(str(src), None, FAILED, f"{type(exc).__name__}: {exc}",
                          before, before, quality)


# --------------------------------------------------------------------------
# API publique
# --------------------------------------------------------------------------
def optimize_jpeg(src: PathLike, dst: Optional[PathLike] = None,
                  quality: int = DEFAULT_QUALITY, *,
                  subsampling: int = DEFAULT_SUBSAMPLING,
                  min_gain: float = DEFAULT_MIN_GAIN,
                  overwrite: bool = False,
                  max_pixels: int = DEFAULT_MAX_PIXELS,
                  root: Optional[PathLike] = None) -> OptimizeResult:
    """Recompresse un JPEG sans redimensionner.

    ``dst`` None ou identique à ``src`` exige ``overwrite=True`` (sinon
    ``ValueError``). Si la sortie n'est pas plus légère d'au moins ``min_gain``
    (fraction, 0.05 = 5 %), l'original est conservé (si ``dst`` diffère de
    ``src``, il y est copié tel quel pour que ``dst`` existe toujours).
    """
    check_quality(quality)
    src_p = Path(src)
    dst_p = Path(dst) if dst is not None else src_p
    in_place = dst is None or _same_path(src_p, dst_p)
    if in_place and not overwrite:
        raise ValueError("écrasement de l'original refusé : overwrite=True requis")
    try:
        before = src_p.stat().st_size
    except OSError as exc:
        return _fail(src_p, exc, quality=quality)

    def res(status, reason, after, d):
        return OptimizeResult(str(src_p), str(d) if d else None, status, reason,
                              before, after, quality)

    def keep_original(reason):
        if not in_place:
            _atomic_copy(src_p, dst_p)
            return res(SKIPPED, reason, before, dst_p)
        return res(SKIPPED, reason, before, src_p)

    try:
        img = _open_checked(src_p, max_pixels, root)
        try:
            if img.format != "JPEG":
                return res(SKIPPED, REASON_NOT_JPEG, before, None)
            work, icc = _prepare(img, flatten=False)
            data = _encode(work, quality, subsampling, icc)
        finally:
            img.close()
        after = len(data)
        if after >= before:
            return keep_original(REASON_NO_GAIN)
        if (before - after) / before < min_gain:
            return keep_original(REASON_SMALL_GAIN)
        _atomic_write(dst_p, data)
        return res(OPTIMIZED, "", after, dst_p)
    except Exception as exc:  # image illisible, bombe, hors racine, E/S...
        return _fail(src_p, exc, before, quality)


def jpeg_derivative(src: PathLike, dst: PathLike,
                    quality: int = DEFAULT_QUALITY, *,
                    subsampling: int = DEFAULT_SUBSAMPLING,
                    max_pixels: int = DEFAULT_MAX_PIXELS,
                    root: Optional[PathLike] = None) -> OptimizeResult:
    """Crée une copie dérivée JPG depuis un PNG/JPG (source jamais modifiée).

    Transparence aplatie sur fond blanc. Si le JPG est plus lourd que la
    source, la source est copiée telle quelle avec son extension d'origine à
    côté de ``dst`` : utiliser ``result.destination`` (chemin réel).
    """
    check_quality(quality)
    src_p, dst_p = Path(src), Path(dst)
    if _same_path(src_p, dst_p):
        raise ValueError("la destination du dérivé doit différer de la source")
    try:
        before = src_p.stat().st_size
        img = _open_checked(src_p, max_pixels, root)
        try:
            if img.format not in ("PNG", "JPEG"):
                return OptimizeResult(str(src_p), None, SKIPPED,
                                      "ignoré : format non pris en charge",
                                      before, before, quality)
            work, icc = _prepare(img, flatten=True)
            data = _encode(work, quality, subsampling, icc)
        finally:
            img.close()
        if len(data) >= before:
            real = dst_p.with_suffix(src_p.suffix)
            if not _same_path(src_p, real):
                _atomic_copy(src_p, real)
            return OptimizeResult(str(src_p), str(real), SKIPPED,
                                  "ignoré : JPG plus lourd, copie de la source conservée",
                                  before, before, quality)
        _atomic_write(dst_p, data)
        return OptimizeResult(str(src_p), str(dst_p), OPTIMIZED, "",
                              before, len(data), quality)
    except Exception as exc:
        return _fail(src_p, exc, locals().get("before", 0), quality)


def thumbnail_derivative(src: PathLike, dst: PathLike, max_width: int = 480,
                         quality: int = DEFAULT_QUALITY, *,
                         max_aspect: float = 3.0,
                         subsampling: int = DEFAULT_SUBSAMPLING,
                         max_pixels: int = DEFAULT_MAX_PIXELS,
                         root: Optional[PathLike] = None) -> OptimizeResult:
    """Vignette JPG de largeur <= ``max_width`` (jamais agrandie).

    Si hauteur/largeur dépasse ``max_aspect``, seul le haut de la page est
    conservé (recadrage à ``largeur * max_aspect`` de hauteur).
    """
    check_quality(quality)
    if max_width < 1 or max_aspect <= 0:
        raise ValueError("max_width et max_aspect doivent être positifs")
    src_p, dst_p = Path(src), Path(dst)
    if _same_path(src_p, dst_p):
        raise ValueError("la destination de la vignette doit différer de la source")
    try:
        before = src_p.stat().st_size
        img = _open_checked(src_p, max_pixels, root)
        try:
            work, icc = _prepare(img, flatten=True)
        finally:
            img.close()
        w, h = work.size
        if h > w * max_aspect:
            work = work.crop((0, 0, w, max(1, int(w * max_aspect))))
        if w > max_width:
            nh = max(1, round(work.height * max_width / w))
            work = work.resize((max_width, nh), Image.LANCZOS)
        data = _encode(work, quality, subsampling, icc)
        _atomic_write(dst_p, data)
        return OptimizeResult(str(src_p), str(dst_p), OPTIMIZED, "",
                              before, len(data), quality)
    except Exception as exc:
        return _fail(src_p, exc, locals().get("before", 0), quality)


def tile_derivatives(src: PathLike, dst_dir: PathLike, stem: str,
                     tile_height: int = 1600,
                     quality: int = DEFAULT_QUALITY, *,
                     subsampling: int = DEFAULT_SUBSAMPLING,
                     max_pixels: int = DEFAULT_MAX_PIXELS,
                     root: Optional[PathLike] = None) -> list:
    """Découpe l'image complète en tranches JPG ``<stem>_<NN>.jpg``.

    Largeur d'origine conservée, aucune réduction ; chaque tranche mesure au
    plus ``tile_height`` px de haut (même encodage que ``jpeg_derivative``).
    Retourne une liste d'``OptimizeResult`` dans l'ordre haut -> bas (la taille
    de la source n'est comptée que sur la 1re tranche, pour que les totaux d'un
    ``CompressionReport`` restent exacts). En cas d'erreur : liste d'un seul
    résultat ``failed`` (aucun fichier partiel conservé).
    """
    check_quality(quality)
    if tile_height < 1:
        raise ValueError("tile_height doit être positif")
    src_p, dst_d = Path(src), Path(dst_dir)
    written: list = []
    try:
        before = src_p.stat().st_size
        img = _open_checked(src_p, max_pixels, root)
        try:
            work, icc = _prepare(img, flatten=True)
        finally:
            img.close()
        w, h = work.size
        results = []
        for number, top in enumerate(range(0, h, tile_height), start=1):
            part = work.crop((0, top, w, min(h, top + tile_height)))
            data = _encode(part, quality, subsampling, icc)
            target = dst_d / f"{stem}_{number:02d}.jpg"
            _atomic_write(target, data)
            written.append(target)
            first = number == 1
            results.append(OptimizeResult(
                str(src_p), str(target), OPTIMIZED, "",
                before if first else 0, len(data), quality))
        return results
    except Exception as exc:
        for path in written:
            try:
                path.unlink()
            except OSError:
                pass
        return [_fail(src_p, exc, locals().get("before", 0), quality)]


# --------------------------------------------------------------------------
# Lot et rapport
# --------------------------------------------------------------------------
def _fmt_size(n: float) -> str:
    if n < 1024:
        return f"{int(n)} o"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} Ko".replace(".", ",")
    return f"{n / 1024 ** 2:.2f} Mo".replace(".", ",")


@dataclass
class CompressionReport:
    results: list = field(default_factory=list)
    quality: int = DEFAULT_QUALITY

    def add(self, result: OptimizeResult) -> OptimizeResult:
        self.results.append(result)
        return result

    def _ok(self):
        return [r for r in self.results if r.status != FAILED]

    @property
    def total_before(self) -> int:
        return sum(r.bytes_before for r in self._ok())

    @property
    def total_after(self) -> int:
        return sum(r.bytes_after for r in self._ok())

    @property
    def saved_bytes(self) -> int:
        return self.total_before - self.total_after

    @property
    def saved_percent(self) -> float:
        tb = self.total_before
        return 100.0 * self.saved_bytes / tb if tb else 0.0

    @property
    def optimized_count(self) -> int:
        return sum(r.status == OPTIMIZED for r in self.results)

    @property
    def skipped_count(self) -> int:
        return sum(r.status == SKIPPED for r in self.results)

    @property
    def failed_count(self) -> int:
        return sum(r.status == FAILED for r in self.results)

    @property
    def failures(self) -> list:
        return [(r.source, r.reason) for r in self.results if r.status == FAILED]

    def format_report(self) -> str:
        lines = [
            f"Optimisation JPEG (qualité {self.quality})",
            f"Poids avant : {_fmt_size(self.total_before)}",
            f"Poids après : {_fmt_size(self.total_after)}",
            f"Gain : {_fmt_size(max(self.saved_bytes, 0))} "
            f"({self.saved_percent:.1f} %)".replace(".", ","),
            f"Optimisées : {self.optimized_count} - Ignorées : "
            f"{self.skipped_count} - Échecs : {self.failed_count}",
        ]
        skipped = [r for r in self.results if r.status == SKIPPED]
        if skipped:
            lines.append("Ignorées :")
            lines += [f"  - {Path(r.source).name} : {r.reason}" for r in skipped]
        if self.failed_count:
            lines.append("Échecs :")
            lines += [f"  - {Path(s).name} : {why}" for s, why in self.failures]
        return "\n".join(lines)


def optimize_batch(paths: Iterable[PathLike], dst_dir: Optional[PathLike] = None,
                   quality: int = DEFAULT_QUALITY, *,
                   subsampling: int = DEFAULT_SUBSAMPLING,
                   min_gain: float = DEFAULT_MIN_GAIN,
                   overwrite: bool = False,
                   max_pixels: int = DEFAULT_MAX_PIXELS,
                   root: Optional[PathLike] = None) -> CompressionReport:
    """Optimise une liste de fichiers ; ne lève jamais pour une image donnée.

    Sans ``dst_dir`` les fichiers sont réécrits sur place : ``overwrite=True``
    obligatoire (``ValueError`` sinon).
    """
    check_quality(quality)
    if dst_dir is None and not overwrite:
        raise ValueError("écrasement refusé : fournir dst_dir ou overwrite=True")
    report = CompressionReport(quality=quality)
    for p in paths:
        src_p = Path(p)
        dst = Path(dst_dir) / src_p.name if dst_dir is not None else None
        try:
            r = optimize_jpeg(src_p, dst, quality, subsampling=subsampling,
                              min_gain=min_gain, overwrite=overwrite,
                              max_pixels=max_pixels, root=root)
        except Exception as exc:  # ex. ValueError de collision dst == src
            r = _fail(src_p, exc, quality=quality)
        report.add(r)
    return report
