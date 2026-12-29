"""Offline demo only. Each plan gets its own disposable library."""

import json
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

SOURCE = "默认收藏夹"
FOLDERS = ("数字电路", "嵌入式", "PCB 设计", "待复习")
VIDEOS = {
    "V01": ("异步 FIFO 的跨时钟设计", "逻辑实验室", "18:42"),
    "V02": ("用状态机实现串口接收", "逻辑实验室", "12:06"),
    "V03": ("STM32 定时器与 PWM 调光", "动手学硬件", "09:15"),
    "V04": ("四层板的回流路径", "布线手记", "24:38"),
    "V05": ("逻辑分析仪抓取 I²C 波形", "桌面仪器室", "07:50"),
    "V06": ("旧版开发板安装指南", "动手学硬件", "05:20"),
}
TTL = 300


def seed():
    return {SOURCE: list(VIDEOS), **{f: [] for f in FOLDERS}}


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    action: Literal["move", "copy", "remove"]
    video: str
    target: str | None = None
    reason: str = Field(min_length=1, max_length=42)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.video not in VIDEOS:
            raise ValueError("只接受样例中的视频编号")
        if self.action == "remove":
            if self.target is not None:
                raise ValueError("移除不接受目标夹")
        elif self.target not in FOLDERS:
            raise ValueError("目标不在演练收藏夹中")
        if not self.reason.strip() or any(
            unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in self.reason
        ):
            raise ValueError("理由必须为单行可见文字")
        return self


SAMPLE = (
    Proposal(video="V01", action="move", target="数字电路", reason="主题是 FPGA 跨时钟域。"),
    Proposal(video="V02", action="move", target="数字电路", reason="重点是硬件状态机的时序。"),
    Proposal(video="V03", action="move", target="嵌入式", reason="主要讲解单片机外设。"),
    Proposal(video="V04", action="move", target="PCB 设计", reason="讨论叠层与布线。"),
    Proposal(video="V05", action="copy", target="待复习", reason="还要用于调试，保留原收藏。"),
    Proposal(video="V06", action="remove", reason="教程版本较早，建议手动核对。"),
)

# Extra examples make a full inbox, with a few intentionally ambiguous choices.
_MORE = [
    (
        "数字电路",
        "逻辑实验室",
        [
            ("阻塞与非阻塞赋值", "比较时序逻辑的写法。"),
            ("在 FPGA 上点亮第一盏灯", "用数字逻辑控制 LED。"),
            ("按键消抖的两种实现", "使用计数器与移位寄存器。"),
            ("用波形排查复位时序", "关注时钟边沿与复位信号。"),
            ("译码器与数码管扫描", "组合逻辑的应用。"),
            ("给仿真写一个自检模块", "用测试平台检查硬件逻辑。"),
            ("建立时间与保持时间", "围绕时序约束展开。"),
            ("用流水线提高吞吐率", "演示寄存器切分。"),
        ],
    ),
    (
        "嵌入式",
        "动手学硬件",
        [
            ("串口 DMA 丢包排查", "从中断和缓存入手排错。"),
            ("用 FreeRTOS 管理任务", "涉及实时调度。"),
            ("从零配置交叉编译", "编译目标为 ARM 开发板。"),
            ("GPIO 输入的上拉和下拉", "讲解引脚状态。"),
            ("I²C 总线如何应答", "用传感器演示读写时序。"),
            ("第一次用 J-Link 调试", "演示断点与内存查看。"),
            ("低功耗唤醒实验", "配置睡眠和唤醒中断。"),
        ],
    ),
    (
        "PCB 设计",
        "布线手记",
        [
            ("差分对等长怎么做", "讲解高速走线。"),
            ("电源去耦的摆放顺序", "用版图比较回路面积。"),
            ("从原理图到 Gerber", "演示制板前的检查。"),
            ("开关电源布局示范", "分析电感与回路。"),
            ("阻抗控制入门", "介绍叠层和线宽。"),
        ],
    ),
    (
        "待复习",
        "桌面仪器室",
        [
            ("示波器触发的三个用法", "仪器操作可反复查阅。"),
            ("SPI 波形解码练习", "同时涉及固件与硬件。"),
            ("电流探头校准步骤", "下次测量前要复查。"),
            ("看懂数据手册的极限参数", "适合作为设计检查清单。"),
            ("排查电路噪声的顺序", "通用排障流程，保留原项。"),
        ],
    ),
    (None, "动手学硬件", [("已停更的工具链试用版", "可能有历史价值，需本人决定。")]),
]
for target, author, entries in _MORE:
    for title, reason in entries:
        n = len(VIDEOS) + 1
        key = f"V{n:02d}"
        VIDEOS[key] = (title, author, f"{4 + n * 7 % 27:02d}:{n * 17 % 60:02d}")
        SAMPLE += (
            Proposal(
                video=key,
                action="remove" if not target else "copy" if target == "待复习" else "move",
                target=target,
                reason=reason,
            ),
        )


class Store:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, data TEXT NOT NULL)")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=4)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    @staticmethod
    def _save(db, p):
        db.execute(
            "INSERT OR REPLACE INTO plans VALUES (?,?)",
            (p["id"], json.dumps(p, ensure_ascii=False)),
        )
        return p

    @classmethod
    def _load(cls, db, key):
        if not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("无效计划号")
        row = db.execute("SELECT data FROM plans WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("未找到该演练计划")
        p = json.loads(row[0])
        if p["status"] in {"pending", "draft"} and time.time() >= p["deadline"]:
            p["status"] = "expired"
            cls._save(db, p)
        return p

    @staticmethod
    def _draft(changes, library, original=None):
        return dict(
            id=uuid4().hex,
            demo=True,
            original=original,
            status="draft",
            deadline=int(time.time()) + 1800,
            changes=changes,
            library=library,
            applied=[],
        )

    def create(self, changes):
        if not 1 <= len(changes) <= len(VIDEOS) or len(set(c.video for c in changes)) != len(
            changes
        ):
            raise ValueError("请提议 1–32 条不重复的样例视频")
        with self.transaction() as db:
            return self._save(db, self._draft([p.model_dump() for p in changes], seed()))

    def status(self, key):
        with self.transaction() as db:
            return self._load(db, key)

    @staticmethod
    def _waiting(db, now):
        row = db.execute(
            "SELECT id FROM plans WHERE json_extract(data,'$.status')='pending' "
            "AND json_extract(data,'$.deadline') > ? LIMIT 1",
            (now,),
        ).fetchone()
        return row[0] if row else None

    def waiting(self):
        with self.transaction() as db:
            return self._waiting(db, int(time.time()))

    def submit(self, key):
        with self.transaction() as db:
            p = self._load(db, key)
            opened = p["status"] == "draft"
            if opened:
                now = int(time.time())
                if self._waiting(db, now):
                    return {**p, "opened": False, "busy": True}
                p.update(status="pending", deadline=now + TTL)
                self._save(db, p)
            return {**p, "opened": opened}

    def fail(self, key):
        with self.transaction() as db:
            p = self._load(db, key)
            if p["status"] == "pending":
                p["status"] = "failed"
                self._save(db, p)
            return p

    def undo(self, key):
        with self.transaction() as db:
            p = self._load(db, key)
            if p["status"] != "applied" or p["original"]:
                raise ValueError("只能撤销已完成的整理")
            return self._save(db, self._draft(p["applied"], p["library"], key))

    @staticmethod
    def revise(original, action, target):
        # The desk may switch between move and copy, never synthesize a removal.
        if (action == "remove") != (original["action"] == "remove"):
            raise ValueError("不能增减原提案中的移除范围")
        return Proposal.model_validate({**original, "action": action, "target": target})

    def finish(self, key, selection: dict[int, str | None] | None, *, modes=None):
        """Native window callback only. No command-line or tool entry for this method."""
        with self.transaction() as db:
            p = self._load(db, key)
            if p["status"] == "draft":
                raise ValueError("计划尚未提交")
            if p["status"] != "pending":
                return p
            if selection is None:
                p["status"] = "rejected"
            elif p["original"]:
                original = self._load(db, p["original"])
                if original["status"] != "applied" or original["library"] != p["library"]:
                    p["status"] = "stale"
                else:
                    original.update(status="undone", library=seed())
                    self._save(db, original)
                    p.update(status="restored", library=seed(), applied=p["changes"])
            else:
                if not selection:
                    raise ValueError("未选择任何变更")
                for i, target in sorted(selection.items()):
                    if type(i) is not int or not 0 <= i < len(p["changes"]):
                        raise ValueError("选择超出原计划")
                    original = p["changes"][i]
                    action = (modes or {}).get(i, original["action"])
                    change = self.revise(original, action, target)
                    if change.action != "copy":
                        p["library"][SOURCE].remove(change.video)
                    if target is not None:
                        p["library"][target].append(change.video)
                    p["applied"].append(change.model_dump())
                p["status"] = "applied"
            return self._save(db, p)
