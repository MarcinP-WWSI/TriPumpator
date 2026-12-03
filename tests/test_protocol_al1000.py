"""Testy protokołu AL-1000 (Basic) — przeniesione wprost z __main__."""

from __future__ import annotations

import pytest

from core.transport.protocol_al1000 import (
    AL1000CommError, build_command, parse_response,
)


def test_status_ok():
    r = parse_response(b"\x021I\x03")
    assert (r.address, r.status) == (1, "I")
    assert not r.is_alarm and not r.is_error


def test_status_with_data():
    r = parse_response(b"\x021SNEAL1000V2.2\x03")
    assert r.data == "NEAL1000V2.2" and r.status == "S"


def test_alarm_frame():
    r = parse_response(b"\x021A?S\x03")
    assert r.is_alarm and r.alarm == "S" and "STALL" in r.status_text


def test_error_frame():
    r = parse_response(b"\x021S?OOR\x03")
    assert r.is_error and r.error == "OOR" and r.error_text


def test_error_empty():
    r = parse_response(b"\x020S?\x03")
    assert r.is_error and r.error == ""      # samo "?" = nierozpoznana


def test_build_command():
    assert build_command(1, "run") == b"1RUN\r"
    assert build_command(0) == b"0\r"


@pytest.mark.parametrize("bad", [
    b"", b"\x021I", b"1I\x03", b"\x02XI\x03",
])
def test_bad_frame_raises(bad):
    with pytest.raises(AL1000CommError):
        parse_response(bad)