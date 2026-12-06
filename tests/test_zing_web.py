"""Tests for zing-web: the config it writes must be one the filter accepts."""

import importlib.machinery
import importlib.util
import ipaddress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def web():
    return load("zing_web", ROOT / "zing-web")


@pytest.fixture(scope="module")
def zing():
    return load("zing_escpos_for_web", ROOT / "zing-escpos")


@pytest.mark.parametrize("preset", ["labels-100x150", "roll-50mm"])
def test_presets_round_trip_through_the_filter(web, zing, tmp_path, preset):
    conf = tmp_path / "zing.conf"
    web.write_config(zing, web.PRESETS[preset], str(conf))
    values = zing.load_config(str(conf), env={})
    for key, value in web.PRESETS[preset].items():
        assert web.fmt(values[key]) == str(value)
    zing.Geometry(values)


def test_invalid_geometry_is_refused_and_the_file_kept(web, zing, tmp_path):
    conf = tmp_path / "zing.conf"
    web.write_config(zing, web.PRESETS["roll-50mm"], str(conf))
    before = conf.read_text()
    with pytest.raises(ValueError):
        web.write_config(zing, {**web.PRESETS["roll-50mm"], "label_width_mm": 500}, str(conf))
    assert conf.read_text() == before


def test_previous_config_is_kept(web, zing, tmp_path):
    conf = tmp_path / "zing.conf"
    web.write_config(zing, web.PRESETS["labels-100x150"], str(conf))
    web.write_config(zing, web.PRESETS["roll-50mm"], str(conf))
    assert "pitch_mm = 153" in (tmp_path / "zing.conf.prev").read_text()


def test_test_pdf_has_the_requested_page_size(web):
    pdf = web.test_pdf(50, 40, "Zing (test)")
    assert pdf.startswith(b"%PDF-1.4")
    assert b"/MediaBox [0 0 141.73 113.39]" in pdf
    assert pdf.rstrip().endswith(b"%%EOF")


def test_usage_reads_the_filter_log_lines_newest_first(web):
    log = (
        "I [06/Dec/2026:15:01:31 +0000] [Job 53] zing-escpos: 1 labels, 40.0 mm\n"
        "D [06/Dec/2026:15:01:32 +0000] [Job 53] something else\n"
        "I [06/Dec/2026:15:04:52 +0000] [Job 54] zing-escpos: 2 labels, 188.8 mm\n"
    )
    assert web.usage(log) == [
        ("06/Dec/2026:15:04:52 +0000", 54, 2, 188.8),
        ("06/Dec/2026:15:01:31 +0000", 53, 1, 40.0),
    ]


def test_only_allowed_networks_get_in(web):
    nets = [ipaddress.ip_network("192.168.0.0/16"), ipaddress.ip_network("127.0.0.0/8")]
    assert web.allowed("192.168.0.108", nets)
    assert web.allowed("::ffff:192.168.0.108", nets)
    assert not web.allowed("100.110.18.39", nets)
    assert not web.allowed("garbage", nets)


def test_filter_logs_paper_used(zing, capsys):
    geom = zing.Geometry(zing.DEFAULTS)
    zing.log_usage(geom, 2, 2 * geom.pitch_dots)
    assert "INFO: zing-escpos: 2 labels, 306.0 mm" in capsys.readouterr().err
