import base64
import io
import time

from PIL import Image
from pypdf import PdfReader

from berichtsheft import pdf, store

A4_H = 841.89


def make_report(i=1, betrieb="Tätigkeit", schule="Schule"):
    return {
        "id": f"r{i}",
        "nummer": i,
        "jahr": 2025,
        "kalenderwoche": i,
        "ausbildungswoche": i,
        "datum_start": "2025-01-06",
        "datum_ende": "2025-01-10",
        "betrieb": betrieb,
        "schule": schule,
    }


def data():
    d = store.empty_data()
    d["profile"].update(first_name="Erika", last_name="Mustermann")
    return d


def read(content):
    reader = PdfReader(io.BytesIO(content))
    return reader, [p.extract_text() for p in reader.pages]


LONG = "\n\n".join(f"Absatz {i}: " + "Lorem ipsum dolor sit amet, äöü ß € – " * 30 for i in range(12))


def test_a4_short_report_is_one_page():
    content, pages = pdf.render([make_report()], data(), "a4")
    reader, texts = read(content)
    assert pages == 1 and len(reader.pages) == 1
    assert abs(float(reader.pages[0].mediabox.height) - A4_H) < 1
    assert "Ausbildungsnachweis" in texts[0] and "Mustermann, Erika" in texts[0]
    assert "Seite" not in texts[0]  # no footer for single page reports


def test_a4_long_report_is_split_with_continuation_header_and_footer():
    content, pages = pdf.render([make_report(betrieb=LONG)], data(), "a4")
    reader, texts = read(content)
    assert pages >= 3
    assert all(abs(float(p.mediabox.height) - A4_H) < 1 for p in reader.pages)
    assert f"Seite 1 von {pages}" in texts[0]
    assert "(Fortsetzung)" in texts[1] and f"Seite 2 von {pages}" in texts[1]
    full = "".join(texts)
    for i in range(12):
        assert f"Absatz {i}:" in full  # nothing lost
    assert "Ausbildender" in texts[-1]  # signature block at the end


def test_a4_each_report_starts_on_new_page_and_counts_per_report():
    reports = [make_report(1, betrieb=LONG), make_report(2)]
    content, pages = pdf.render(reports, data(), "a4")
    reader, texts = read(content)
    last = texts[-1]
    assert "Nummer" in last and "Seite" not in last  # report 2 alone on its page
    assert f"Ausbildungsnachweis Nr. 1 – Seite 1 von {pages - 1}" in texts[0]


def test_pageless_one_page_per_report_with_content_height():
    reports = [make_report(1, betrieb=LONG), make_report(2)]
    content, pages = pdf.render(reports, data(), "pageless")
    reader, texts = read(content)
    assert pages == 2 and len(reader.pages) == 2
    h_long = float(reader.pages[0].mediabox.height)
    h_short = float(reader.pages[1].mediabox.height)
    assert h_long > 2 * A4_H  # grows as needed
    assert h_short < A4_H  # shrinks as needed
    assert all(f"Absatz {i}:" in texts[0] for i in range(12))


def test_text_is_escaped_and_long_words_wrap():
    report = make_report(betrieb="<b>kein</b> & HTML\n" + "X" * 3000)
    for mode in ("a4", "pageless"):
        content, _ = pdf.render([report], data(), mode)
        _, texts = read(content)
        assert "<b>kein</b> & HTML" in "".join(texts)


def test_signature_is_embedded():
    buf = io.BytesIO()
    Image.new("RGBA", (300, 80), (0, 0, 255, 255)).save(buf, "PNG")
    d = data()
    d["profile"].update(
        apply_signature=True,
        signature="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
        signature_place="Unna",
    )
    content, _ = pdf.render([make_report()], d, "a4")
    reader, texts = read(content)
    assert "Unna," in texts[0]
    assert len(reader.pages[0].images) == 1


def test_bulk_export_performance():
    reports = [make_report(i, betrieb="Zeile\n" * 15, schule="Thema\n" * 5) for i in range(1, 61)]
    t = time.monotonic()
    content, pages = pdf.render(reports, data(), "a4")
    assert pages == 60
    assert time.monotonic() - t < 20


def _signature_pdf(**placement):
    buf = io.BytesIO()
    Image.new("RGBA", (300, 80), (0, 0, 255, 255)).save(buf, "PNG")
    d = data()
    d["profile"].update(
        apply_signature=True,
        signature="data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
        **placement,
    )
    content, _ = pdf.render([make_report()], d, "a4")
    page = PdfReader(io.BytesIO(content)).pages[0]
    return page, content


def _image_bbox(content):
    import pymupdf

    doc = pymupdf.open(stream=content, filetype="pdf")
    return doc[0].get_image_rects(doc[0].get_images()[0][0])[0]


def test_signature_placement_scale_rotate_offset():
    pytest = __import__("pytest")
    pytest.importorskip("pymupdf")
    _, base = _signature_pdf()
    _, moved = _signature_pdf(signature_scale=200, signature_offset_x=10, signature_offset_y=5)
    b, m = _image_bbox(base), _image_bbox(moved)
    assert abs(m.width - 2 * b.width) < 1 and abs(m.height - 2 * b.height) < 1
    mm_pt = 72 / 25.4
    assert abs((m.x0 + m.x1) / 2 - (b.x0 + b.x1) / 2 - 10 * mm_pt) < 1  # 10 mm to the right
    assert abs((m.y0 + m.y1) / 2 - (b.y0 + b.y1) / 2 + 5 * mm_pt) < 1  # 5 mm up (PDF->screen y flips)
    _, rotated = _signature_pdf(signature_rotation=90)
    r = _image_bbox(rotated)
    assert abs(r.width - b.height) < 1 and abs(r.height - b.width) < 1  # rotated by 90°


def test_signature_placement_invalid_values_fall_back():
    page, _ = _signature_pdf(signature_scale="abc", signature_rotation=None)
    assert len(page.images) == 1
