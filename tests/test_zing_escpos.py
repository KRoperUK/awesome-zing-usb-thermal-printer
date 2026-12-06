"""Tests for the zing-escpos CUPS filter.

Every one of these pins a failure that is silent on real hardware — the printer has
no way to report what it made of a job, so a wrong filter just produces blank labels
or an image walking off the top of the stock.
"""

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

FILTER = Path(__file__).resolve().parents[1] / "zing-escpos"


@pytest.fixture(scope="module")
def zing():
    loader = importlib.machinery.SourceFileLoader("zing_escpos", str(FILTER))
    spec = importlib.util.spec_from_loader("zing_escpos", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def geom(zing):
    return zing.Geometry(zing.DEFAULTS)


def pbm(path, width, height, fill=None):
    """Write a P4 bitmap; `fill` is (x0, y0, x1, y1) to ink a solid rectangle."""
    bpr = (width + 7) // 8
    rows = [bytearray(bpr) for _ in range(height)]
    if fill:
        x0, y0, x1, y1 = fill
        for y in range(y0, y1):
            for x in range(x0, x1):
                rows[y][x >> 3] |= 0x80 >> (x & 7)
    path.write_bytes(b"P4\n%d %d\n" % (width, height) + b"".join(bytes(r) for r in rows))


def canvas_for(zing, geom, path, width, height, fill=None):
    pbm(path, width, height, fill)
    w, h, bits = zing.read_pbm(str(path))
    bits, w, h = zing.fit(geom, bits, w, h)
    return zing.to_canvas(geom, bits, w, h)


def ink_rows(geom, canvas):
    bpr = geom.bytes_per_row
    return [y for y in range(geom.pitch_dots) if canvas[y * bpr : (y + 1) * bpr].strip(b"\x00")]


# --- geometry -------------------------------------------------------------


def test_defaults_match_the_known_good_stock(zing, geom):
    # 153 mm at 300 dpi. A job that is not exactly one pitch drifts every time.
    assert geom.head_dpi == 300
    assert geom.pitch_dots == 1807
    assert geom.label_dots == 1772
    assert geom.label_width_dots == 1176
    assert geom.offset_dots == 118
    assert geom.usable_dots == 1689


def test_geometry_is_derived_from_the_config(zing):
    custom = dict(zing.DEFAULTS, label_height_mm=100.0, pitch_mm=102.0, label_width_mm=50.0)
    geom = zing.Geometry(custom)
    assert geom.label_dots == 1181  # 100 mm at 300 dpi
    assert geom.pitch_dots == 1205  # 102 mm
    assert geom.label_width_dots == 584  # 50 mm rounded down to a byte boundary


def test_config_file_overrides_defaults(zing, tmp_path):
    conf = tmp_path / "zing.conf"
    conf.write_text("pitch_mm = 160\nmargin_mm = 0\n# a comment\n", encoding="utf-8")
    values = zing.load_config(str(conf), env={})
    assert values["pitch_mm"] == 160
    assert values["margin_mm"] == 0
    assert values["dpi"] == zing.DEFAULTS["dpi"]


def test_missing_config_file_falls_back_to_defaults(zing, tmp_path):
    values = zing.load_config(str(tmp_path / "absent.conf"), env={})
    assert values == zing.DEFAULTS


def test_rejects_geometry_that_cannot_print(zing):
    with pytest.raises(ValueError):
        zing.Geometry(dict(zing.DEFAULTS, label_width_mm=500.0))
    with pytest.raises(ValueError):
        zing.Geometry(dict(zing.DEFAULTS, pitch_mm=100.0, label_height_mm=150.0))


# --- raster framing -------------------------------------------------------


def test_canvas_advances_exactly_one_pitch(zing, geom, tmp_path):
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", geom.label_width_dots, geom.label_dots)
    out = zing.build_frame(geom, canvas)

    assert len(canvas) == geom.bytes_per_row * geom.pitch_dots
    assert out[8] | out[9] << 8 == geom.pitch_dots


def test_header_declares_bytes_per_row_not_dots(zing, geom, tmp_path):
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", geom.label_width_dots, geom.label_dots)
    out = zing.build_frame(geom, canvas)

    assert out[:2] == b"\x1b@"
    assert out[2:6] == b"\x1d\x76\x30\x00"
    # Getting this wrong wedges the printer: it waits for a row that never arrives.
    assert out[6] | out[7] << 8 == geom.bytes_per_row


def test_no_gap_advance_is_emitted(zing, geom, tmp_path):
    # GS FF and FF were both verified to do nothing on this printer; relying on them
    # is what made the accumulated drift hard to see.
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", geom.label_width_dots, geom.label_dots)
    out = zing.build_frame(geom, canvas)
    assert not out.endswith(b"\x1d\x0c")


# --- page fitting ---------------------------------------------------------


def test_landscape_page_is_rotated_upright(zing, geom):
    bits = bytes(160 // 8 * 80)
    _, width, height = zing.fit(geom, bits, 160, 80)
    assert (width, height) == (80, 160), "landscape content should be turned upright"


def test_portrait_page_is_left_alone(zing, geom):
    bits = bytes(80 // 8 * 160)
    _, width, height = zing.fit(geom, bits, 80, 160)
    assert (width, height) == (80, 160)


def test_half_layout_turns_a_portrait_page_sideways(zing):
    # A half slot is wide and short, so a portrait page left upright has to shrink to
    # the slot's height and wastes over half the label's width. Turning it fills the slot.
    bits = bytes(80 // 8 * 160)
    _, width, height = zing.fit(half_geom(zing), bits, 80, 160)
    assert (width, height) == (160, 80)


def test_half_layout_uses_the_label_width(zing):
    # The bug this pins: the page was fitted against the whole label instead of the
    # half slot it has to fill, so a 100x150 mm page printed 40 mm wide on a 100 mm
    # label and looked lost in the middle.
    half = half_geom(zing)
    dpi = zing.render_dpi(half, 283.0, 425.0)
    width = round(425.0 / 72.0 * dpi)  # rotated, so the page height becomes its width
    usable = half.label_width_dots - 2 * half.margin_dots
    assert width <= usable
    assert width >= usable * 0.9


def test_oversized_page_is_scaled_not_cropped(zing, geom):
    # A4, as a Mac sends when printing a shipping label from Preview.
    dpi = zing.render_dpi(geom, 595.0, 842.0)
    width = round(595.0 / 72.0 * dpi)
    height = round(842.0 / 72.0 * dpi)

    assert width <= geom.label_width_dots - 2 * geom.margin_dots
    assert height <= geom.usable_dots - 2 * geom.margin_dots


def test_content_starts_at_the_head_offset(zing, geom, tmp_path):
    # On load the printer puts the label edge at the tear bar, past the head, so a job
    # starts before the label. Content must be shifted down or it prints on the backing.
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", 600, 900, fill=(0, 0, 600, 900))
    assert ink_rows(geom, canvas)[0] >= geom.offset_dots


def test_centring_leaves_symmetric_margins(zing, geom, tmp_path):
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", 600, 900, fill=(0, 0, 600, 900))
    rows = ink_rows(geom, canvas)

    assert rows, "content should be present"
    top, bottom = rows[0], rows[-1]
    assert abs(top - geom.offset_dots - (geom.pitch_dots - 1 - bottom)) <= 1


def test_content_never_prints_beyond_the_pitch(zing, geom, tmp_path):
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", 600, 900, fill=(0, 0, 600, 900))
    assert ink_rows(geom, canvas)[-1] < geom.pitch_dots


def test_too_wide_content_is_centred_and_cropped(zing, geom, tmp_path):
    width, height = 1600, 1700
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", width, height, fill=(0, 0, width, 10))

    bpr = geom.bytes_per_row
    rows = ink_rows(geom, canvas)
    assert rows, "the centred band should be visible"
    first = canvas[rows[0] * bpr : (rows[0] + 1) * bpr]
    assert first[0] != 0, "the left edge should be inked after centring a too-wide page"
    assert first[-1] != 0, "the right edge should be inked after centring a too-wide page"


# --- job hygiene ----------------------------------------------------------


def test_job_removes_its_temp_directory(zing, tmp_path, monkeypatch):
    created = []
    real_mkdtemp = zing.tempfile.mkdtemp

    def record(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created.append(path)
        return path

    def fake_pdftoppm(cmd, **kwargs):
        # pdftoppm writes its pages next to the prefix it is given.
        Path(cmd[-1] + "-1.pbm").write_bytes(b"P4\n1 1\n\x00")
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setattr(zing.tempfile, "mkdtemp", record)
    monkeypatch.setattr(zing, "page_size", lambda p: zing.PAGE_FALLBACK_PT)
    monkeypatch.setattr(zing, "emit", lambda geom, page, out, copies: (0, 0))
    monkeypatch.setattr(zing.subprocess, "run", fake_pdftoppm)

    src = tmp_path / "job.pdf"
    src.write_bytes(b"pdf")
    assert zing.main(["zing-escpos", "1", "u", "t", "1", "", str(src)], env={}) == 0

    assert created, "the filter should have created a working directory"
    for path in created:
        assert not Path(path).exists(), "a job must not leave rendered pages behind"


def test_failed_job_also_removes_its_temp_directory(zing, tmp_path, monkeypatch):
    created = []
    real_mkdtemp = zing.tempfile.mkdtemp

    def record(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created.append(path)
        return path

    monkeypatch.setattr(zing.tempfile, "mkdtemp", record)
    monkeypatch.setattr(zing, "page_size", lambda p: zing.PAGE_FALLBACK_PT)
    monkeypatch.setattr(
        zing.subprocess,
        "run",
        lambda *a, **k: type("Result", (), {"returncode": 1, "stderr": b""})(),
    )

    src = tmp_path / "job.pdf"
    src.write_bytes(b"pdf")
    assert zing.main(["zing-escpos", "1", "u", "t", "1", "", str(src)], env={}) == 1

    for path in created:
        assert not Path(path).exists(), "a failed job must not leave its temp directory behind"


def test_bad_configuration_is_reported_not_ignored(zing, tmp_path):
    conf = tmp_path / "zing.conf"
    conf.write_text("label_width_mm = 900\n", encoding="utf-8")
    assert zing.main(["zing-escpos"], env={"ZING_ESCPOS_CONFIG": str(conf)}) == 1


def test_unreadable_configuration_is_reported_not_a_traceback(zing, tmp_path, monkeypatch):
    # A config only root can read is an easy mistake and used to kill the filter
    # with a PermissionError traceback, which says nothing useful.
    conf = tmp_path / "zing.conf"
    conf.write_text("pitch_mm = 200\n", encoding="utf-8")

    def refuse(*args, **kwargs):
        raise PermissionError(13, "Permission denied", str(conf))

    monkeypatch.setattr(zing, "load_config", refuse)
    assert zing.main(["zing-escpos"], env={}) == 1


# --- copies ---------------------------------------------------------------


def run_job(zing, monkeypatch, tmp_path, copies, capture):
    """Run main() with rendering stubbed out, recording the copy count it passes."""

    def fake_pdftoppm(cmd, **kwargs):
        Path(cmd[-1] + "-1.pbm").write_bytes(b"P4\n1 1\n\x00")
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setattr(zing, "page_size", lambda p: zing.PAGE_FALLBACK_PT)
    monkeypatch.setattr(zing.subprocess, "run", fake_pdftoppm)
    # emit returns (frames, rows) for the usage log line; the stub records and returns none.
    monkeypatch.setattr(zing, "emit", lambda *a, **k: (capture(*a, **k), (0, 0))[1])

    src = tmp_path / "job.pdf"
    src.write_bytes(b"pdf")
    return zing.main(["zing-escpos", "1", "u", "t", copies, "", str(src)], env={})


def test_copy_count_from_argv_is_used(zing, tmp_path, monkeypatch):
    # The PPD declares cupsManualCopies, so CUPS does not repeat the output itself.
    # Ignoring argv[4] therefore loses copies silently.
    seen = []
    rc = run_job(zing, monkeypatch, tmp_path, "3", lambda g, p, o, copies=1: seen.append(copies))
    assert rc == 0
    assert seen == [3], "a 3-copy job must ask emit for 3"


def test_a_single_copy_is_the_default(zing, tmp_path, monkeypatch):
    seen = []
    rc = run_job(zing, monkeypatch, tmp_path, "1", lambda g, p, o, copies=1: seen.append(copies))
    assert rc == 0
    assert seen == [1]


def test_nonsense_copy_count_falls_back_to_one(zing, tmp_path, monkeypatch):
    seen = []
    rc = run_job(zing, monkeypatch, tmp_path, "", lambda g, p, o, copies=1: seen.append(copies))
    assert rc == 0
    assert seen == [1]


def test_emit_repeats_the_frame_for_each_copy(zing, geom, tmp_path):
    import io

    page = tmp_path / "p.pbm"
    pbm(page, geom.label_width_dots, geom.label_dots)

    out = io.BytesIO()
    zing.emit(geom, [str(page)], out, copies=3)
    one = io.BytesIO()
    zing.emit(geom, [str(page)], one, copies=1)

    label = one.getvalue()
    assert label, "one copy should write a frame"
    assert out.getvalue() == label * 3


# --- page sizes -----------------------------------------------------------


def test_page_with_no_area_does_not_divide_by_zero(zing, geom):
    # A malformed PDF can report a zero-sized page; that used to raise.
    assert zing.render_dpi(geom, 0.0, 0.0) == geom.head_dpi
    assert zing.render_dpi(geom, 0.0, 800.0) == geom.head_dpi


# --- half layout ----------------------------------------------------------


def half_geom(zing):
    return zing.Geometry(dict(zing.DEFAULTS, layout="half"))


def test_half_layout_covers_the_whole_usable_height(zing, geom):
    half = half_geom(zing)
    assert half.page_split == 2
    # The slots between them must cover every usable row: an off-by-one here
    # silently drops the last row of the label.
    assert half.quadrant_dots * 2 >= half.usable_dots
    assert half.quadrant_dots * 2 - half.usable_dots < half.page_split
    assert geom.page_split == 1


def test_half_layout_slots_do_not_overlap(zing):
    half = half_geom(zing)
    top = range(half.offset_dots, half.offset_dots + half.quadrant_dots)
    bottom = range(half.offset_dots + half.quadrant_dots, half.offset_dots + half.usable_dots)
    assert not set(top) & set(bottom), "the two halves must not share rows"


def test_half_layout_scales_a_page_to_half_height(zing, geom):
    half = half_geom(zing)
    # The same page must render smaller in half mode, because it only gets half
    # the label height to fit into.
    assert zing.render_dpi(half, 283.0, 425.0) < zing.render_dpi(geom, 283.0, 425.0)


def test_two_pages_make_one_label_in_half_mode(zing, tmp_path):
    import io

    half = half_geom(zing)
    pages = []
    for name in ("a", "b"):
        page = tmp_path / f"{name}.pbm"
        pbm(page, half.label_width_dots, half.quadrant_dots, fill=(0, 0, 200, 10))
        pages.append(str(page))

    both = io.BytesIO()
    zing.emit(half, pages, both)
    first = io.BytesIO()
    zing.emit(half, [pages[0]], first)

    # One label, not two.
    assert len(both.getvalue()) == len(first.getvalue())
    # And the second page must actually have landed: same size, different content.
    assert both.getvalue() != first.getvalue(), "the bottom half should not be blank"


def test_full_layout_gives_one_label_per_page(zing, geom, tmp_path):
    import io

    pages = []
    for name in ("a", "b"):
        page = tmp_path / f"{name}.pbm"
        pbm(page, geom.label_width_dots, geom.label_dots)
        pages.append(str(page))

    out = io.BytesIO()
    zing.emit(geom, pages, out)

    one = io.BytesIO()
    zing.emit(geom, [pages[0]], one)
    assert out.getvalue() == one.getvalue() * 2


def test_odd_page_count_leaves_the_other_half_blank(zing, tmp_path):
    import io

    half = half_geom(zing)
    pages = []
    for name in ("a", "b", "c"):
        page = tmp_path / f"{name}.pbm"
        pbm(page, half.label_width_dots, half.quadrant_dots)
        pages.append(str(page))

    out = io.BytesIO()
    zing.emit(half, pages, out)
    # Three pages at two per label is two labels, the last half empty.
    assert len(out.getvalue()) == len(zing.build_frame(half, zing.to_canvas(half, b"", 0, 0))) * 2


def test_job_option_overrides_the_config(zing):
    values = dict(zing.DEFAULTS, layout="full")
    assert zing.resolve_layout(values, {}) == "full"
    assert zing.resolve_layout(values, {"zinglayout": "half"}) == "half"
    # Case and padding from a print dialog must not matter.
    assert zing.resolve_layout(values, {"zinglayout": " Half "}) == "half"


def test_job_options_are_read_from_argv(zing):
    # A Python filter's argv is shifted one: CUPS's $5 options land at argv[5].
    argv = ["z", "42", "lp", "doc.pdf", "2", "zingLayout=half number-up=1", "/tmp/job.pdf"]
    assert zing.parse_options(argv) == {"zinglayout": "half", "number-up": "1"}
    assert zing.parse_options(["z", "42", "lp", "doc.pdf", "1", "", "/tmp/job.pdf"]) == {}


def test_a_bad_layout_name_is_rejected(zing):
    with pytest.raises(ValueError):
        zing.Geometry(dict(zing.DEFAULTS, layout="sideways"))


def test_layout_can_be_set_in_the_config(zing, tmp_path):
    conf = tmp_path / "zing.conf"
    conf.write_text("layout = half\n", encoding="utf-8")
    values = zing.load_config(str(conf), env={})
    assert values["layout"] == "half"
    assert zing.Geometry(values).page_split == 2


def test_50mm_roll_example_is_valid_and_centred(zing, tmp_path):
    values = zing.load_config(str(FILTER.parent / "zing-escpos.conf.50mm.example"), env={})
    geom = zing.Geometry(values)
    # 50 mm rounds down to whole bytes, and one job is exactly one pitch.
    assert geom.label_width_dots == 584
    assert geom.pitch_dots == 472
    canvas = canvas_for(zing, geom, tmp_path / "p.pbm", 300, 200, fill=(0, 0, 300, 200))
    # The last 10 mm of every job is blank, so the strip clears the tear bar.
    assert max(ink_rows(geom, canvas)) < geom.pitch_dots - geom.tail_dots
    bpr = geom.bytes_per_row
    cols = [i for i in range(bpr) if any(canvas[y * bpr + i] for y in range(geom.pitch_dots))]
    # Centred on the 1200-dot head: the same number of blank bytes either side.
    assert cols[0] == bpr - 1 - cols[-1]


def test_continuous_fits_page_to_width_and_feeds_its_own_length(zing, tmp_path):
    values = zing.load_config(str(FILTER.parent / "zing-escpos.conf.50mm.example"), env={})
    geom = zing.Geometry(values)
    # A 4 x 6 in page rendered to fit the printable width: 100 x 150 mm becomes 50 x 75 mm.
    dpi = zing.render_dpi(geom, 283, 425)
    assert dpi == pytest.approx((geom.label_width_dots - 2 * geom.margin_dots) / (283 / 72))
    page = tmp_path / "p.pbm"
    width, height = 560, 840
    pbm(page, width, height, fill=(0, 0, width, height))
    page_geom, canvas = zing.draw_page(geom, str(page), 0)
    assert page_geom.pitch_dots == height + 2 * geom.margin_dots + geom.tail_dots
    rows = ink_rows(page_geom, canvas)
    # Not rotated. The tail sits at the canvas top, which build_frame sends last, so the
    # blank feed comes out after the content.
    assert rows[0] == geom.tail_dots + geom.margin_dots
    assert rows[-1] == page_geom.pitch_dots - geom.margin_dots - 1
    frame = zing.build_frame(page_geom, canvas)
    body = frame[len(frame) - page_geom.tail_dots * geom.bytes_per_row :]
    assert not body.strip(b"\x00")


def test_ink_box_finds_the_inked_rectangle(zing, tmp_path):
    page = tmp_path / "p.pbm"
    pbm(page, 100, 80, fill=(13, 20, 61, 55))
    width, height, bits = zing.read_pbm(str(page))
    assert zing.ink_box(bits, width, height) == (13, 20, 61, 55)
    pbm(page, 100, 80)
    assert zing.ink_box(zing.read_pbm(str(page))[2], 100, 80) is None
