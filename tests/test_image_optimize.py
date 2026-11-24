"""Tests d'image_optimize (compatibles pytest et /tmp/run_all.py)."""
import os
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageCms, ImageDraw, ImageFont, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import image_optimize as io_  # noqa: E402

# Seuil documenté : différence absolue moyenne par canal (0-255) à q=75
# sur une capture texte+dégradé ; une valeur < 3 est visuellement imperceptible.
MAX_MEAN_ABS_DIFF = 3.0


def make_screenshot(path, size=(800, 600)):
    w, h = size
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = (x * 255 // w, y * 255 // h, 180)
    d = ImageDraw.Draw(img)
    d.rectangle((40, 40, w - 40, 200), fill=(255, 255, 255))
    f = ImageFont.load_default(size=22)
    for i in range(6):
        d.text((60, 55 + i * 24), f"Ligne {i} : texte rouge sur blanc 0123", fill=(200, 0, 0), font=f)
    img.save(path, "PNG")
    return img


def make_jpg(path, quality=98, **kw):
    img = Image.open(path.with_suffix(".png")) if path.with_suffix(".png").exists() else None
    if img is None:
        img = make_screenshot(path.with_suffix(".png"))
    img.save(path, "JPEG", quality=quality, subsampling=0, **kw)
    return path


def test_quality_out_of_range(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    for q in (59, 96, 0, 100):
        with pytest.raises(ValueError):
            io_.optimize_jpeg(src, tmp_path / "o.jpg", quality=q)
        with pytest.raises(ValueError):
            io_.jpeg_derivative(src, tmp_path / "d.jpg", quality=q)


def test_default_quality_is_75(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    r = io_.optimize_jpeg(src, tmp_path / "o.jpg")
    assert r.quality == 75 and r.status == "optimized"


def test_dimensions_preserved_and_lighter(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    dst = tmp_path / "o.jpg"
    r = io_.optimize_jpeg(src, dst)
    assert r.status == "optimized"
    assert r.bytes_after < r.bytes_before == src.stat().st_size
    assert r.bytes_after == dst.stat().st_size
    with Image.open(src) as a, Image.open(dst) as b:
        assert a.size == b.size
        assert b.format == "JPEG"
        assert b.info.get("progressive") or b.info.get("progression")


def test_quality_loss_small_on_text_screenshot(tmp_path):
    src = make_jpg(tmp_path / "a.jpg", quality=98)
    dst = tmp_path / "o.jpg"
    assert io_.optimize_jpeg(src, dst, 75).status == "optimized"
    with Image.open(src) as a, Image.open(dst) as b:
        diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
        mean = sum(ImageStat.Stat(diff).mean) / 3
    assert mean < MAX_MEAN_ABS_DIFF, mean


def test_exif_gps_removed_icc_kept(tmp_path):
    base = make_screenshot(tmp_path / "a.png")
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    exif = Image.Exif()
    exif[0x010F] = "FakeCam"
    exif[0x0112] = 1
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (48.0, 51.0, 24.0)
    src = tmp_path / "meta.jpg"
    base.save(src, "JPEG", quality=98, exif=exif, icc_profile=icc, comment=b"secret")
    with Image.open(src) as im:
        assert im.info.get("exif") and im.info.get("icc_profile") == icc
    dst = tmp_path / "out.jpg"
    r = io_.optimize_jpeg(src, dst)
    assert r.status == "optimized", r
    with Image.open(dst) as im:
        assert im.info.get("icc_profile") == icc
        assert not im.info.get("exif")
        assert len(im.getexif()) == 0
        assert not im.info.get("comment")
    raw = dst.read_bytes()
    assert b"FakeCam" not in raw and b"secret" not in raw and b"Exif" not in raw
    assert b"http://ns.adobe.com/xap" not in raw


def test_exif_orientation_applied(tmp_path):
    img = Image.new("RGB", (400, 200), (255, 255, 255))
    ImageDraw.Draw(img).rectangle((0, 0, 100, 100), fill=(255, 0, 0))
    exif = Image.Exif()
    exif[0x0112] = 6  # rotation 90 horaire à l'affichage
    src = tmp_path / "rot.jpg"
    img.save(src, "JPEG", quality=99, exif=exif)
    dst = tmp_path / "rot_o.jpg"
    r = io_.optimize_jpeg(src, dst, min_gain=0.0)
    assert r.status == "optimized", r
    with Image.open(dst) as im:
        assert im.size == (200, 400)  # orientation appliquée aux pixels
        assert not im.getexif().get(0x0112)


def test_png_refused_by_optimize_jpeg(tmp_path):
    png = tmp_path / "a.png"
    make_screenshot(png)
    dst = tmp_path / "o.jpg"
    r = io_.optimize_jpeg(png, dst)
    assert r.status == "skipped" and r.reason == "ignoré : format non JPEG"
    assert not dst.exists()
    # PNG déguisé en .jpg : le format réel compte
    fake = tmp_path / "fake.jpg"
    fake.write_bytes(png.read_bytes())
    assert io_.optimize_jpeg(fake, tmp_path / "o2.jpg").reason == "ignoré : format non JPEG"


def test_overwrite_required(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    before = src.read_bytes()
    with pytest.raises(ValueError):
        io_.optimize_jpeg(src)
    with pytest.raises(ValueError):
        io_.optimize_jpeg(src, src)
    with pytest.raises(ValueError):
        io_.optimize_jpeg(src, tmp_path / "." / "a.jpg")
    assert src.read_bytes() == before
    r = io_.optimize_jpeg(src, overwrite=True)
    assert r.status == "optimized" and src.stat().st_size < len(before)
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".tmp_")] == []


def test_never_heavier_already_compressed(tmp_path):
    make_screenshot(tmp_path / "a.png")
    src = tmp_path / "low.jpg"
    Image.open(tmp_path / "a.png").save(src, "JPEG", quality=20, subsampling=2)
    dst = tmp_path / "o.jpg"
    r = io_.optimize_jpeg(src, dst, quality=95)
    assert r.status == "skipped" and r.reason == "ignoré : pas de gain"
    assert r.bytes_after == r.bytes_before
    assert dst.read_bytes() == src.read_bytes()


def test_insignificant_gain_skipped(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    first = tmp_path / "once.jpg"
    assert io_.optimize_jpeg(src, first).status == "optimized"
    r = io_.optimize_jpeg(first, tmp_path / "twice.jpg", min_gain=0.05)
    assert r.status == "skipped"
    assert r.reason in ("ignoré : gain non significatif", "ignoré : pas de gain")
    # seuil explicite très élevé sur un gain réel
    r2 = io_.optimize_jpeg(src, tmp_path / "x.jpg", min_gain=0.99)
    assert r2.status == "skipped" and r2.reason == "ignoré : gain non significatif"


def test_corrupt_file_failed_without_exception(tmp_path):
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"\xff\xd8\xff\xe0 pas vraiment un jpeg")
    r = io_.optimize_jpeg(bad, tmp_path / "o.jpg")
    assert r.status == "failed" and r.reason
    r2 = io_.optimize_jpeg(tmp_path / "absent.jpg", tmp_path / "o.jpg")
    assert r2.status == "failed"


def test_pixel_limit_failed(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    r = io_.optimize_jpeg(src, tmp_path / "o.jpg", max_pixels=1000)
    assert r.status == "failed" and "trop grande" in r.reason


def test_root_blocks_symlink_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = make_jpg(tmp_path / "outside.jpg")
    link = root / "link.jpg"
    os.symlink(outside, link)
    inside = root / "in.jpg"
    inside.write_bytes(outside.read_bytes())
    assert io_.optimize_jpeg(link, tmp_path / "o1.jpg", root=root).status == "failed"
    assert io_.optimize_jpeg(inside, tmp_path / "o2.jpg", root=root).status == "optimized"


def test_derivative_png_rgba_flattened_on_white(tmp_path):
    png = tmp_path / "t.png"
    img = Image.effect_noise((300, 300), 60).convert("RGBA")  # source lourde
    img.paste((0, 0, 0, 0), (0, 0, 90, 300))  # bande transparente à gauche
    img.paste((0, 0, 255, 255), (100, 100, 200, 200))
    img.save(png)
    dst = tmp_path / "t.jpg"
    r = io_.jpeg_derivative(png, dst)
    assert r.status == "optimized", r
    assert r.destination == str(dst) and png.exists()
    with Image.open(dst) as out:
        assert out.mode == "RGB" and out.size == (300, 300)
        r_, g_, b_ = out.getpixel((10, 10))  # zone transparente
        assert min(r_, g_, b_) >= 250
        assert out.getpixel((150, 150))[2] > 200


def test_derivative_palette_transparency_flattened(tmp_path):
    p = Image.new("RGBA", (50, 50), (0, 0, 0, 0)).convert("P")
    p.info["transparency"] = 0
    png = tmp_path / "p.png"
    p.save(png, transparency=0)
    # gros fichier source pour que le JPG soit plus léger : on ajoute du bruit PNG
    big = Image.effect_noise((400, 400), 60).convert("RGB")
    big.save(tmp_path / "n.png")
    r = io_.jpeg_derivative(tmp_path / "n.png", tmp_path / "n.jpg")
    assert r.status == "optimized"
    io_.jpeg_derivative(png, tmp_path / "p.jpg")  # ne doit pas lever


def test_derivative_heavier_copies_source(tmp_path):
    png = tmp_path / "tiny.png"
    Image.new("RGB", (64, 64), (255, 255, 255)).save(png, optimize=True)
    dst = tmp_path / "out" / "tiny.jpg"
    r = io_.jpeg_derivative(png, dst)
    assert r.status == "skipped"
    assert r.destination == str(dst.with_suffix(".png"))
    assert Path(r.destination).read_bytes() == png.read_bytes()
    assert not dst.exists()


def test_derivative_same_path_refused(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    with pytest.raises(ValueError):
        io_.jpeg_derivative(src, src)


def test_thumbnail_resize_and_crop(tmp_path):
    png = tmp_path / "long.png"
    Image.new("RGB", (1000, 8000), (10, 120, 200)).save(png)
    dst = tmp_path / "th.jpg"
    r = io_.thumbnail_derivative(png, dst, max_width=250, max_aspect=2.0)
    assert r.status == "optimized"
    with Image.open(dst) as t:
        assert t.size == (250, 500)  # haut de page uniquement, ratio 2
    # pas d'agrandissement
    small = tmp_path / "s.png"
    Image.new("RGB", (100, 80), (1, 2, 3)).save(small)
    io_.thumbnail_derivative(small, tmp_path / "s.jpg", max_width=250)
    with Image.open(tmp_path / "s.jpg") as t:
        assert t.size == (100, 80)


def test_batch_report(tmp_path):
    make_screenshot(tmp_path / "a.png")
    good = make_jpg(tmp_path / "good.jpg")
    low = tmp_path / "low.jpg"
    Image.open(tmp_path / "a.png").save(low, "JPEG", quality=20, subsampling=2)
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"garbage")
    png = tmp_path / "a.png"
    out = tmp_path / "out"
    rep = io_.optimize_batch([good, low, bad, png], out, quality=75)
    assert rep.optimized_count == 1
    assert rep.skipped_count == 2
    assert rep.failed_count == 1
    assert rep.failures[0][0] == str(bad) and rep.failures[0][1]
    ok = [r for r in rep.results if r.status != "failed"]
    assert rep.total_before == sum(r.bytes_before for r in ok)
    assert rep.total_after == sum(r.bytes_after for r in ok)
    assert rep.saved_bytes == rep.total_before - rep.total_after > 0
    exp = 100.0 * rep.saved_bytes / rep.total_before
    assert abs(rep.saved_percent - exp) < 1e-9
    txt = rep.format_report()
    for needle in ("qualité 75", "Ko", "Optimisées : 1", "Ignorées : 2", "Échecs : 1",
                   "bad.jpg", "format non JPEG", "%"):
        assert needle in txt, needle
    assert good.stat().st_size > (out / "good.jpg").stat().st_size


def test_batch_requires_overwrite_or_dst_dir(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    with pytest.raises(ValueError):
        io_.optimize_batch([src])
    with pytest.raises(ValueError):
        io_.optimize_batch([src], quality=10)
    rep = io_.optimize_batch([src], overwrite=True)
    assert rep.optimized_count == 1


def test_report_size_format():
    assert io_._fmt_size(512) == "512 o"
    assert io_._fmt_size(2048) == "2,0 Ko"
    assert io_._fmt_size(3 * 1024 ** 2) == "3,00 Mo"


def test_gain_measure_printout(tmp_path):
    src = make_jpg(tmp_path / "a.jpg")
    r = io_.optimize_jpeg(src, tmp_path / "o.jpg")
    print(f"GAIN q75: {r.bytes_before} -> {r.bytes_after} "
          f"({100 * (r.bytes_before - r.bytes_after) / r.bytes_before:.1f} %)")
    assert r.bytes_after < r.bytes_before


def test_tile_derivatives_split_and_keep_width(tmp_path):
    src = tmp_path / "tall.png"
    Image.new("RGB", (300, 4000), (10, 120, 200)).save(src, "PNG")
    raw = src.read_bytes()
    out = io_.tile_derivatives(src, tmp_path / "t", "abc", tile_height=1600)
    assert [Path(r.destination).name for r in out] == [
        "abc_01.jpg", "abc_02.jpg", "abc_03.jpg"]
    sizes = [Image.open(r.destination).size for r in out]
    assert sizes == [(300, 1600), (300, 1600), (300, 800)]
    assert out[0].bytes_before == len(raw) and out[1].bytes_before == 0
    assert src.read_bytes() == raw


def test_tile_derivatives_small_and_failure(tmp_path):
    src = tmp_path / "s.png"
    Image.new("RGB", (100, 50), "white").save(src, "PNG")
    out = io_.tile_derivatives(src, tmp_path / "t", "s")
    assert len(out) == 1 and Image.open(out[0].destination).size == (100, 50)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"nope")
    res = io_.tile_derivatives(bad, tmp_path / "t2", "bad")
    assert len(res) == 1 and res[0].status == io_.FAILED
    assert not (tmp_path / "t2").exists() or not list((tmp_path / "t2").iterdir())
    with pytest.raises(ValueError):
        io_.tile_derivatives(src, tmp_path / "t", "s", quality=10)


def test_long_capture_above_pillow_warning_is_processed(tmp_path):
    """Capture longue > ~89 Mpx (seuil d'avertissement Pillow) mais sous
    max_pixels : elle doit être traitée, pas refusée (pack Web_Map réel)."""
    from PIL import Image
    import image_optimize as io
    src = tmp_path / "long.png"
    Image.new("RGB", (1440, 63000), (245, 245, 245)).save(src)  # 90,7 Mpx
    card = io.thumbnail_derivative(src, tmp_path / "card.jpg", max_width=260)
    assert card.status == "optimized", card.reason
    tiles = io.tile_derivatives(src, tmp_path / "tiles", "long")
    assert tiles and all(t.status == "optimized" for t in tiles)
    # Au-delà de la limite explicite : refus propre, sans exception.
    refused = io.thumbnail_derivative(src, tmp_path / "x.jpg", max_width=260,
                                      max_pixels=50_000_000)
    assert refused.status == "failed"
