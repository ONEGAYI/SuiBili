"""Independent, local WebView2 reviewer. Never imported by the MCP server."""

from pathlib import Path
from threading import RLock
from time import monotonic

from pydantic import BaseModel, ConfigDict

from .plans import FOLDERS, SOURCE, VIDEOS, Store


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    video: str
    action: str
    target: str | None


class Review:
    """Bind one window to one inbox item. Only the local UI gets the decision methods."""

    def __init__(self, store: Store, key: str | None):
        self._store = store
        self._key = key
        self._receipt = None
        self._ready = 0.0
        self._closed = False
        self._lock = RLock()  # pywebview dispatches bridge calls on different threads.

    def _bind(self, plan):
        self._key = plan["id"]
        self._receipt = plan["changes"] if plan["original"] else None
        self._ready = monotonic() + 0.5

    def snapshot(self):
        with self._lock:
            if self._closed:
                raise ValueError("窗口已关闭")
            if not self._key and (key := self._store.waiting()):
                self._bind(self._store.status(key))
            plan = self._store.status(self._key) if self._key else None
            if plan and plan["status"] != "pending":
                self._receipt = None
            elif plan and plan["original"] and self._receipt is None:
                self._bind(plan)
            return dict(
                plan=plan, receipt=self._receipt, source=SOURCE, folders=FOLDERS, videos=VIDEOS
            )

    def _pending(self):
        plan = self.snapshot()["plan"]
        if not plan or plan["status"] != "pending":
            raise ValueError("没有可处理的待审提案")
        return plan

    def prepare(self, items):
        with self._lock:
            plan = self._pending()
            if self._receipt is not None or not isinstance(items, list) or not items:
                raise ValueError("请返回清单后再核对")
            originals = {op["video"]: op for op in plan["changes"]}
            selected = {}
            for item in items:
                pick = Choice.model_validate(item)
                if pick.video not in originals or pick.video in selected:
                    raise ValueError("清单中有重复或未经提议的视频")
                original = originals[pick.video]
                op = self._store.revise(original, pick.action, pick.target)
                selected[pick.video] = op.model_dump()
            self._receipt = [selected[v] for v in originals if v in selected]
            self._ready = monotonic() + 0.5
            return self.snapshot()

    def back(self):
        with self._lock:
            if self._pending()["original"]:
                raise ValueError("撤销提案不可编辑")
            self._receipt = None
            return self.snapshot()

    def approve(self, acknowledge):
        with self._lock:
            plan = self._pending()
            if not self._receipt or monotonic() < self._ready:
                raise ValueError("请先核对清单")
            if plan["original"]:
                self._store.finish(self._key, {})
            else:
                if any(p["action"] == "remove" for p in self._receipt) and acknowledge is not True:
                    raise ValueError("请单独确认移除项")
                selected = {p["video"]: p for p in self._receipt}
                choices = {
                    i: selected[p["video"]]
                    for i, p in enumerate(plan["changes"])
                    if p["video"] in selected
                }
                self._store.finish(
                    self._key,
                    {i: p["target"] for i, p in choices.items()},
                    modes={i: p["action"] for i, p in choices.items()},
                )
            return self.snapshot()

    def reject(self):
        with self._lock:
            self._pending()
            self._store.finish(self._key, None)
            return self.snapshot()

    def undo(self):
        with self._lock:
            plan = self.snapshot()["plan"]
            if not plan or plan["status"] != "applied":
                raise ValueError("没有可撤销的整理")
            if self._store.waiting():
                raise ValueError("请先处理其他待审提案")
            undo = self._store.submit(self._store.undo(self._key)["id"])
            if not undo["opened"]:
                raise ValueError("请先处理其他待审提案")
            self._bind(undo)
            return self.snapshot()

    def close(self):
        with self._lock:
            self._closed = True
            if self._key:
                self._store.finish(self._key, None)


def shell(title):
    import webview

    # Load just the built HTML string, never serve the working tree on localhost.
    path = Path(__file__).with_name("index.html")
    if not path.is_file():
        raise RuntimeError("安装包缺少审批台资源，请重装包含桌面端的 SuiBili")
    window = webview.create_window(
        title,
        html=path.read_text("utf8"),
        width=1110,
        height=805,
        min_size=(820, 550),
        background_color="#FAFBFC",
    )

    loading = True

    def block_navigation(sender, args):
        nonlocal loading
        # NavigateToString emits a data URI before committing to about:blank.
        if (
            loading
            and not args.IsUserInitiated
            and (args.Uri == "about:blank" or args.Uri.startswith("data:text/html"))
        ):
            loading = False
            return
        args.Cancel = True

    def local_only():
        from System.Windows.Forms import Screen

        frame = window.native
        work = Screen.FromControl(frame).WorkingArea
        frame.Width = min(frame.Width, work.Width)
        frame.Height = min(frame.Height, work.Height)
        control = frame.webview
        control.AllowExternalDrop = False
        control.NavigationStarting += block_navigation

    window.events.before_show += local_only
    return window


def create_window(review):
    window = shell("SuiBili  ·  收藏整理")

    def snapshot():
        data = review.snapshot()
        if data["plan"]:
            window.set_title("SuiBili  ·  收藏整理    /    " + data["plan"]["id"][:8].upper())
        return data

    def done():
        window.destroy()

    def undo():
        review.undo()
        return snapshot()

    window.events.closing += review.close
    window.expose(snapshot, review.prepare, review.back, review.approve, review.reject, undo, done)
    return window


def run(store, key):
    import webview

    create_window(Review(store, key))
    webview.start(gui="edgechromium")
