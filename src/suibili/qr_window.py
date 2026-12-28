"""In-memory QR display for interactive desktop login. No files or URL handoff."""

from PIL import Image
from qrcode import QRCode

from .contracts import SuiError
from .dpi import DpiContext


def _modules(url: str) -> Image.Image:
    qr = QRCode(box_size=1, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").get_image()


def _edge(modules: int, max_pixels: int) -> int:
    # Recompute from the original grid, never rescale a previous monitor's bitmap.
    scale = max_pixels // modules
    if scale < 2:
        raise SuiError("QR_DISPLAY_UNAVAILABLE")
    return modules * scale


def qr_image(url: str, max_pixels: int) -> Image.Image:
    bitmap = _modules(url)
    edge = _edge(bitmap.width, max_pixels)
    return bitmap.resize((edge, edge), Image.Resampling.NEAREST)


class QrWindow:
    """Tk stays on the asyncio thread; pump it while the network task is pending."""

    def __init__(self, url: str):
        self._cancelled = False
        self.root = None
        try:
            import tkinter as tk
        except ImportError:
            raise SuiError("QR_DISPLAY_UNAVAILABLE") from None

        self._bitmap = _modules(url)
        self._count = self._bitmap.width
        self._dpi = DpiContext()
        try:
            root = self.root = tk.Tk()
            root.withdraw()
            root.title("SuiBili · 扫码登录")
            root.configure(bg="white")
            root.resizable(False, False)
            root.protocol("WM_DELETE_WINDOW", self.cancel)
            root.bind("<Escape>", lambda _: self.cancel())
            self._heading = tk.Label(root, text="请用哔哩哔哩 App 扫码", bg="white", fg="#15242f")
            self._panel = tk.Canvas(root, bg="white", borderwidth=0, highlightthickness=0)
            self._footer = tk.Label(
                root,
                text="二维码仅限本人使用，请勿分享   ·   按 Esc 取消",
                bg="white",
                fg="#596774",
            )
            root.update_idletasks()
            self._display = self._dpi.display(root)
            self._layout()
            root.deiconify()
            root.update_idletasks()
            self._dpi.place(root, self._display, center=True)
            root.lift()
            root.update()
        except (ImportError, tk.TclError, OSError, SuiError):
            self.close()
            raise SuiError("QR_DISPLAY_UNAVAILABLE") from None

    def _layout(self) -> None:
        from PIL import ImageTk

        px = self._display.px
        edge = _edge(self._count, self._display.qr_limit())
        self._heading.config(font=("Microsoft YaHei UI", -px(22), "bold"))
        self._heading.pack(pady=(px(22), 0))
        self._panel.configure(width=edge, height=edge)
        self._panel.pack(padx=px(12))
        self._panel.delete("all")
        if self._bitmap is None:
            self._draw_confirmed(edge)
        else:
            code = self._bitmap.resize((edge, edge), Image.Resampling.NEAREST)
            self._photo = ImageTk.PhotoImage(code, master=self.root)
            self._panel.create_image(0, 0, anchor="nw", image=self._photo)
        self._footer.config(font=("Microsoft YaHei UI", -px(14)))
        self._footer.pack(pady=(0, px(20)))
        self.root.update_idletasks()
        self.root.geometry(f"{self.root.winfo_reqwidth()}x{self.root.winfo_reqheight()}")
        self.root.update_idletasks()

    def cancel(self) -> None:
        self._cancelled = True

    def pump(self) -> bool:
        self.root.update()
        if not self._cancelled and self.root.state() == "normal":
            current = self._dpi.display(self.root)
            if current != self._display:
                self._display = current
                self._layout()
                self._dpi.place(self.root, current, center=False)
        return not self._cancelled

    def scanned(self) -> None:
        """Discard the source grid too, so a DPI change cannot redisplay the ticket."""
        self._bitmap = self._photo = None
        self._heading.config(text="已扫码")
        self._footer.config(text="按 Esc 取消")
        self._layout()

    def _draw_confirmed(self, edge: int) -> None:
        px = self._display.px
        x = y = edge // 2
        self._panel.create_oval(
            x - px(36), y - px(68), x + px(36), y + px(4), fill="#e4f6ee", outline=""
        )
        self._panel.create_line(
            x - px(15),
            y - px(33),
            x - px(4),
            y - px(22),
            x + px(16),
            y - px(43),
            fill="#177755",
            width=px(5),
            capstyle="round",
        )
        self._panel.create_text(
            x,
            y + px(46),
            text="请在手机上核对并确认登录",
            fill="#15242f",
            font=("Microsoft YaHei UI", -px(19)),
        )

    def close(self) -> None:
        self._bitmap = self._photo = None
        try:
            if self.root is not None:
                self.root.destroy()
                self.root = None
        finally:
            self._dpi.close()
