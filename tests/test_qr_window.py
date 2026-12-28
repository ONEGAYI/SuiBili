"""Use only synthetic input. CI does not require a desktop or an account."""

import asyncio
import io
import sys
from unittest.mock import Mock

import pytest
from qrcode import QRCode

from suibili import app, cli
from suibili.contracts import SuiError

EXAMPLE = "https://example.invalid/scan?dummy=" + "ABcd34" * 16


@pytest.mark.parametrize("dpi", [96, 120, 144])
@pytest.mark.parametrize("size", [(1440, 900), (1280, 720)])
def test_geometry_scales_in_physical_pixels_and_reserves_chrome(dpi, size):
    from suibili.dpi import Display
    from suibili.qr_window import qr_image

    width, height = size
    work = Display(dpi, (-width, -15, 0, height - 65))
    assert work.px(20) == dpi * 20 / 96
    image = qr_image(EXAMPLE, work.qr_limit())
    assert image.width >= 300
    outer = (image.width + work.px(48), image.height + work.px(158))
    for pos in [(200, 5), (-10000, -1000), (-50, height), (-1000, 20)]:
        x, y = work.position(pos, outer)
        assert -width <= x <= -outer[0]
        assert -15 <= y <= height - 65 - outer[1]
    assert work.position((-1000, 0), outer, center=True) == (
        -width + (width - outer[0]) // 2,
        -15 + (height - 50 - outer[1]) // 2,
    )


def test_display_change_before_and_after_scan_does_not_revive_the_ticket(monkeypatch):
    from suibili.dpi import Display
    from suibili.qr_window import QrWindow, _modules

    image_tk = pytest.importorskip("PIL.ImageTk")
    photo = Mock()
    monkeypatch.setattr(image_tk, "PhotoImage", photo)
    window = QrWindow.__new__(QrWindow)
    window.root = Mock()
    window.root.state.return_value = "normal"
    window._cancelled = False
    window._bitmap = _modules(EXAMPLE)
    window._count = window._bitmap.width
    window._panel, window._heading, window._footer = Mock(), Mock(), Mock()
    window._display = Display(96, (0, 0, 1280, 670))
    new = Display(144, (-1920, 0, 0, 1000))
    window._dpi = Mock()
    window._dpi.display.side_effect = [window._display, new, new, window._display]
    for _ in range(3):
        assert window.pump()
    photo.assert_called_once()
    code = photo.call_args.args[0]
    assert code.width == 12 * window._count == code.height
    window._dpi.place.assert_called_once_with(window.root, new, center=False)
    window.scanned()
    assert window.pump()
    assert window._bitmap is window._photo is None
    assert window._panel.create_text.call_count == 2
    photo.assert_called_once()
    window._panel.create_image.assert_called_once()


def test_thread_dpi_context_is_restored_after_tk_failure(monkeypatch):
    from suibili import qr_window

    tk = pytest.importorskip("tkinter")
    dpi = Mock()
    monkeypatch.setattr(qr_window, "DpiContext", lambda: dpi)
    monkeypatch.setattr(tk, "Tk", Mock(side_effect=tk.TclError("Missing desktop")))
    with pytest.raises(SuiError, match="QR_DISPLAY_UNAVAILABLE"):
        qr_window.QrWindow(EXAMPLE)
    dpi.close.assert_called_once()


@pytest.mark.parametrize("size", [320, 480])
def test_bitmap_is_black_on_white_with_square_modules_and_quiet_zone(size):
    from suibili.qr_window import qr_image

    image = qr_image(EXAMPLE, size)
    assert image.width == image.height <= size
    reference = QRCode(border=4)
    reference.add_data(EXAMPLE)
    reference.make(fit=True)
    matrix = reference.get_matrix()
    scale, remainder = divmod(image.width, len(matrix))
    assert remainder == 0 and scale >= 5
    expected = b"".join(
        b"".join((b"\x00" if dark else b"\xff") * scale for dark in row) * scale for row in matrix
    )
    assert image.convert("L").tobytes() == expected


def interactive_terminal(monkeypatch, tmp_path):
    out = io.StringIO()
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(out, "isatty", lambda: True)
    return out


@pytest.mark.parametrize("error", [None, "LOGIN_EXPIRED", "LOGIN_TIMEOUT", "NETWORK_ERROR"])
async def test_dialog_lifetime_and_no_terminal_art(monkeypatch, error, tmp_path):
    terminal = interactive_terminal(monkeypatch, tmp_path)
    window = Mock()
    show_window = Mock(return_value=window)

    async def simulate(show, *, on_scanned):
        show(EXAMPLE)
        window.close.assert_not_called()
        if error:
            raise SuiError(error)
        on_scanned()

    monkeypatch.setattr(app, "session", lambda: Mock(login=simulate))
    monkeypatch.setattr(cli, "_show_qr", show_window)
    result = await cli.login()
    show_window.assert_called_once_with(EXAMPLE)
    window.close.assert_called_once()
    if error:
        assert result == {"error": error}
    else:
        window.scanned.assert_called_once()
        assert result == {"logged_in": True, "remote_valid": True}
    assert EXAMPLE not in terminal.getvalue()
    assert not list(tmp_path.rglob("*.png"))
    assert not any(EXAMPLE in p.read_text() for p in tmp_path.rglob("*.jsonl"))


async def test_close_cancels_inflight_poll_before_returning(monkeypatch, tmp_path):
    interactive_terminal(monkeypatch, tmp_path)
    stopped = asyncio.Event()
    window = Mock()
    window.pump.return_value = False

    async def poll(show, **kwargs):
        show(EXAMPLE)
        try:
            await asyncio.sleep(0.3)
        finally:
            stopped.set()

    monkeypatch.setattr(app, "session", lambda: Mock(login=poll))
    monkeypatch.setattr(cli, "_show_qr", lambda url: window)
    assert await cli.login() == {"error": "LOGIN_CANCELLED"}
    assert stopped.is_set()
    window.close.assert_called_once()
