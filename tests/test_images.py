from __future__ import annotations

import pytest

from publisher import images, pipeline, store


def result(title, width=1600, height=900, licence="CC0", creator="Jane Doe", source="Flickr"):
    return images.ImageResult(
        title=title,
        creator=creator,
        licence=licence,
        url="https://img.test/a.jpg",
        width=width,
        height=height,
        source=source,
    )


def test_relevant_image_is_chosen():
    results = [
        result("a red car"),
        result("Nvidia graphics card on a desk"),
        result("laptop with graphics card and cooling fans"),
    ]
    pick = images.choose("Nvidia graphics card laptop", results)
    assert pick is not None
    assert "graphics card" in pick.title


def test_landscape_beats_portrait_at_equal_relevance():
    portrait = result("Nvidia graphics card", width=900, height=1600)
    landscape = result("Nvidia graphics card photo", width=1600, height=900)
    pick = images.choose("Nvidia graphics card", [portrait, landscape])
    assert pick.width == 1600


def test_nothing_relevant_means_no_pick():
    results = [result("a red car"), result("sunset over water")]
    assert images.choose("Nvidia graphics card", results) is None


def test_small_images_are_skipped():
    results = [result("Nvidia graphics card", width=120, height=80)]
    assert images.choose("Nvidia graphics card", results) is None


def test_credit_is_plain_text_without_a_link():
    credit = images.credit_line(result("x", creator="Jane Doe", source="Flickr"))
    assert credit == "Jane Doe / Flickr (CC0)"
    assert "http" not in credit


def test_public_domain_licence_reads_naturally():
    assert images.credit_line(result("x", licence="PDM")) == "Jane Doe / Flickr (public domain)"


def test_validate_rejects_a_tiny_file():
    with pytest.raises(images.ImageError):
        images.validate(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)


def test_validate_rejects_a_one_pixel_image():
    import struct
    import zlib

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff")) + chunk(b"IEND", b"")
    png += b"\x00" * 20_000
    with pytest.raises(images.ImageError):
        images.validate(png)


def test_dimensions_are_read_from_png_and_jpeg():
    import struct

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + struct.pack(">II", 800, 450)
    assert images.image_size(png) == (800, 450)
    jpeg = b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 4) + b"\x00\x00" + b"\xff\xc0" + struct.pack(">H", 11) + b"\x08" + struct.pack(">HH", 600, 900) + b"\x00" * 5
    assert images.image_size(jpeg) == (900, 600)


def test_pipeline_waits_for_a_human_when_no_image_is_found(tmp_path):
    from tests.test_pipeline import FakeModel, FakePublisher, FixedDetector

    def no_image(query, dest_dir, source=None, slug="cover", **kwargs):
        raise images.ImageError(f"no relevant CC0 image for {query!r}")

    db = store.Store(tmp_path / "i.db")
    p = pipeline.Pipeline(
        store=db,
        model=FakeModel(),
        publisher_factory=lambda: FakePublisher(),
        detector=FixedDetector(10),
        fetch=lambda url: "text",
        image_fetcher=no_image,
    )
    job = db.create_job("https://example.com/img", "Nvidia driver")
    job = p.draft(job.uid)
    assert job.state == store.AWAITING_IMAGE
    assert "no relevant CC0 image" in (job.last_error or "")


def test_a_human_can_attach_an_image_and_release_the_job(tmp_path):
    from tests.test_pipeline import FakeModel, FakePublisher, FixedDetector
    from tests.test_pipeline import make_pipeline

    p, db = make_pipeline(tmp_path)
    job = db.create_job("https://example.com/manual-img", "Nvidia driver")
    db.transition(job.uid, store.DRAFTED, headline="H", body="B", category="Gaming", tags=["a"], image_credit="")
    db.transition(job.uid, store.AWAITING_IMAGE)
    png = tmp_path / "shot.png"
    png.write_bytes(
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + (1200).to_bytes(4, "big") + (700).to_bytes(4, "big") + b"\x00" * 20_000
    )
    job = p.attach_image(job.uid, str(png), "Studio / Screenshot")
    assert job.state == store.AWAITING_APPROVAL
    assert job.image_credit == "Studio / Screenshot"
