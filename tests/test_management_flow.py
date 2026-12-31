"""Public seams together: only the upstream Bilibili transport is replaced."""

import asyncio
from urllib.parse import parse_qs

import httpx

from suibili import mcp_access, server
from suibili.network import Network
from suibili.web.http import create_app

BV = "BV1234567890"
OWNER = 704
ORIGIN = "http://127.0.0.1:18351"


class Catalog:
    def __init__(self):
        self.in_folders = {11}
        self.writes = []

    def __call__(self, request):
        route = request.url.path
        headers = []
        if route.endswith("/generate"):
            data = {
                "url": "https://passport.bilibili.com/h5-app/passport/login/scan?key=fixture",
                "qrcode_key": "fixture",
            }
        elif route.endswith("/poll"):
            headers = [
                ("Set-Cookie", "SESSDATA=synthetic-session"),
                ("Set-Cookie", "bili_jct=synthetic-csrf"),
            ]
            data = {"code": 0, "refresh_token": "synthetic-refresh"}
        elif route.endswith("/nav"):
            data = {"isLogin": True, "mid": OWNER}
        elif route.endswith("/created/list-all"):
            data = {
                "count": 3,
                "list": [
                    {
                        "id": key,
                        "title": name,
                        "attr": attr,
                        "mid": OWNER,
                        "media_count": int(key in self.in_folders),
                        "fav_state": int(key in self.in_folders),
                    }
                    for key, name, attr in [
                        (11, "默认收藏夹", 0),
                        (22, "数电", 8),
                        (33, "本人可见的去向", 9),
                    ]
                ],
            }
        elif route.endswith("/resource/ids"):
            inside = int(request.url.params["media_id"]) in self.in_folders
            data = {"medias": [{"id": 101, "type": 2}] if inside else []}
        elif route.endswith("/resource/list"):
            key = int(request.url.params["media_id"])
            row = {
                "type": 2,
                "id": 101,
                "attr": 0,
                "title": "触发器",
                "bvid": BV,
                "duration": 120,
                "upper": {"name": "示例"},
            }
            data = {
                "medias": [row] if key in self.in_folders else [],
                "has_more": False,
                "info": {"id": key, "attr": 9 if key == 33 else 8, "upper": {"mid": OWNER}},
            }
        elif route.endswith("/view"):
            data = {
                "bvid": BV,
                "aid": 101,
                "title": "触发器",
                "owner": {"name": "示例", "mid": 42},
                "pages": [{"cid": 202, "page": 1, "part": "触发器", "duration": 120}],
            }
        elif route.endswith("/resource/deal") and request.method == "POST":
            fields = parse_qs(request.content.decode())
            target = int(fields["add_media_ids"][0])
            self.writes.append(target)
            self.in_folders.add(target)
            data = 0
        else:
            raise AssertionError(route)
        return httpx.Response(200, headers=headers, json={"code": 0, "data": data})


async def test_owner_retargets_public_proposal_without_disclosing_private_destination(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    for name in (
        "SUIBILI_MCP_CLIENT",
        "SUIBILI_MCP_NAME",
        "SUIBILI_MCP_LIMIT",
        "SUIBILI_MCP_ACCESS",
    ):
        monkeypatch.delenv(name, raising=False)
    platform = Catalog()
    init = Network.__init__
    monkeypatch.setattr(
        Network, "__init__", lambda self, **kw: init(self, transport=httpx.MockTransport(platform))
    )
    page = create_app(tmp_path, 18351)
    headers = {"Origin": ORIGIN, "X-SuiBili-Device": "d" * 64}
    async with (
        page.router.lifespan_context(page),
        httpx.AsyncClient(base_url=ORIGIN, transport=httpx.ASGITransport(app=page)) as browser,
    ):

        async def call(operation, **data):
            response = await browser.post("/api/" + operation, headers=headers, json=data)
            result = response.json()
            assert response.status_code == 200 and "error" not in result, result
            return result

        assert not (await call("auth.status"))["trusted"]
        challenge = await call("auth.start")
        async with asyncio.timeout(8):
            while (await call("auth.poll", id=challenge["id"]))["status"] != "verified":
                await asyncio.sleep(0.05)
        status = await call("auth.status")
        assert status["trusted"] and status["logged_in"]
        headers["X-SuiBili-Session"] = status["session_id"]
        assert [r["media_id"] for r in (await call("library.list"))["items"]] == ["11", "22", "33"]
        with mcp_access.override(frozenset({"favorites", "favorite_proposals"})):
            agent = server.make_server()

            async def tool(name, **options):
                reply = await agent.call_tool(name, options)
                return reply[1]

            listing = await tool("bili_list", source="favorites")
            assert [folder["media_id"] for folder in listing["items"]] == [11, 22]
            proposal = await tool(
                "bili_fav_propose",
                changes=[
                    {"action": "move", "bvid": BV, "source": 11, "target": 22, "reason": "学习"}
                ],
                open_review=False,
            )
            assert proposal["status"] == "pending", proposal
            plan = proposal["id"]
            view = await call("review.open", id=plan)
            assert view["status"] == "pending", view
            changed = await call(
                "review.revise", review_id=view["review_id"], indices=[0], action="copy", target=33
            )
            assert changed["rows"][0]["action"] == "copy"
            picked = await call(
                "review.select", review_id=changed["review_id"], serial=10, indices=[0]
            )
            assert picked["ok"] and not platform.writes
            receipt = await call(
                "review.execute", review_id=picked["review_id"], indices=[0], confirmed_deletions=[]
            )
            async with asyncio.timeout(8):
                while receipt["status"] == "running":
                    await asyncio.sleep(0.05)
                    receipt = await call("review.status", review_id=picked["review_id"])
            assert receipt["status"] == "applied", receipt
            assert platform.writes == [33] and platform.in_folders == {11, 33}
            outcome = await tool("bili_fav_status", plan_id=plan)
            assert outcome["results"] == ["applied"]
            assert outcome["items"][0]["action"] == "copy"
            assert "target" not in outcome["items"][0]
            assert "本人可见的去向" not in str(outcome)
            assert "synthetic-session" not in str(outcome)
            history = (await call("review.list"))["items"]
            record = next(row for row in history if row["id"] == plan)
            assert record["items"][0]["target"] == "33"
            assert record["items"][0]["original"]["target"] == "22"
            await call("review.clear")
            assert not (await call("review.list"))["items"]
            assert platform.writes == [33]
