"""Testy protokołu Pump 11 Elite — przeniesione wprost z __main__."""

from __future__ import annotations

from core.transport.protocol_p11 import (
    parse_rate, parse_status_line, prompt_of, response_complete,
    split_lines, strip_addr_data,
)


def test_split_lines():
    assert split_lines(b"\n11 Elite 2.0.0.0\r\n:\r") == \
        ["11 Elite 2.0.0.0", ":"]
    assert split_lines(b"") == []


def test_prompt_of():
    assert prompt_of(":") == ":" and prompt_of(">") == ">"
    assert prompt_of("T*") == "T*" and prompt_of("03:") == ":"
    assert prompt_of("12>") == ">"                     # adres bez ':'
    assert prompt_of("11 Elite 2.0.0.0") is None
    assert prompt_of("Command error:") is None


def test_response_complete():
    assert response_complete(b"\n:\r")
    assert response_complete(b"\n11 Elite 2.0.0.0\r\n:\r")
    assert not response_complete(b"")
    assert not response_complete(b"\n11 Elite 2.0.0.0\r")


def test_parse_status_line():
    s = parse_status_line("69444444444 1000 500000000000 I. . .i.")
    assert s and s["running"] and s["direction"] == "INF"
    assert not s["stall"] and not s["target"]
    s = parse_status_line("0 0 0 w. . .w.")
    assert s and not s["running"] and s["direction"] == "WDR"
    s = parse_status_line("0 0 0 i . S . i .")   # spacje między flagami
    assert s and s["stall"] and not s["running"]
    s = parse_status_line("12:0 0 0 i. . .i.")
    assert s and not s["running"] and s["direction"] == "INF"
    assert parse_status_line("garbage") is None
    assert parse_status_line("1 2 3") is None


def test_strip_addr_data():
    assert strip_addr_data("12:26.020 ml/hr") == "26.020 ml/hr"
    assert strip_addr_data("11 Elite 2.0.0.0") == "11 Elite 2.0.0.0"


def test_parse_rate():
    r = parse_rate("26.020 ml/min")
    assert abs(r["ml_per_h"] - 1561.2) < 1e-9
    r = parse_rate("100 u/h")
    assert abs(r["ml_per_h"] - 0.1) < 1e-12
    r = parse_rate("25.05 n/min")
    assert abs(r["ml_per_h"] - 1.503e-3) < 1e-9
    r = parse_rate("5.5 µl/s")
    assert abs(r["ml_per_h"] - 19.8) < 1e-9
    assert parse_rate("bla") is None
    assert parse_rate("12 m") is None