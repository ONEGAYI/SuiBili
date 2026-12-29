"""Sample library and independent simulated inbox. No personal favorites access."""

import os
from pathlib import Path
from typing import Any

from suibili.app import home

from .plans import FOLDERS, SAMPLE, SOURCE, VIDEOS, Proposal, Store, seed


def desk():
    base = os.environ.get("SUIBILI_DEMO_HOME")
    folder = Path(base) if base else home() / "demo"
    if not folder.is_absolute():
        raise ValueError("演练目录必须是绝对路径")
    return Store(folder / "simulation.sqlite3")


def make_server(store):
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP(
        "SuiBili Favorites Demo",
        instructions=(
            "离线审批演练，每份计划是独立的虚构收藏库。先用 bili_fav_sample 获取编号。"
            "计划只允许提交给人，不能替用户批准，不能通过其他工具代操作窗口。"
        ),
        log_level="WARNING",
    )
    read = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=read)
    def bili_fav_sample() -> dict[str, Any]:
        """只返回模拟视频、预设收藏夹和演练前的收藏关系。"""
        return dict(demo=True, source=SOURCE, folders=list(FOLDERS), videos=VIDEOS, library=seed())

    @server.tool(annotations=write)
    def bili_fav_plan(changes: list[Proposal]) -> dict[str, Any]:
        """提议 1–32 条模拟变更。只能从默认收藏夹移动、复制或移除，不会执行。"""
        return store.create(changes)

    @server.tool(annotations=write)
    def bili_fav_submit(plan_id: str) -> dict[str, Any]:
        """投递至独立审批台。请用户打开审批台核对。busy=true 时仍是草稿，不要循环提交。"""
        plan = store.submit(plan_id)
        plan.pop("opened")
        if plan["status"] == "pending":
            plan["delivery"] = "inbox"
        return plan

    @server.tool(annotations=read)
    def bili_fav_status(plan_id: str) -> dict[str, Any]:
        """查询状态；applied 是实际采用的操作，library 是模拟结果。"""
        return store.status(plan_id)

    @server.tool(annotations=write)
    def bili_fav_undo(plan_id: str) -> dict[str, Any]:
        """为已完成的模拟变更生成待提交的撤销提案，同样需要人工审批。"""
        return store.undo(plan_id)

    return server


def start(mode):
    if mode == "sample":
        from tempfile import TemporaryDirectory

        from .window import run

        with TemporaryDirectory(prefix="suibili-favorites-") as temp:
            store = Store(Path(temp) / "sample.db")
            key = store.create(SAMPLE)["id"]
            store.submit(key)
            run(store, key)
        return
    store = desk()
    if mode == "demo-mcp":
        make_server(store).run(transport="stdio")
        return
    from .window import run

    run(store, None)
