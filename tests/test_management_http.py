"""Use the actual Web ASGI surface with fake, already bound test devices."""

import re
from unittest.mock import AsyncMock

import httpx
import pytest

from suibili.contracts import SuiError

ORIGIN = "http://127.0.0.1:21234"
HEADERS = {"Origin": ORIGIN, "X-SuiBili-Device": "a" * 64, "X-SuiBili-Session": "active"}


@pytest.fixture
async def browser(tmp_path, monkeypatch):
    from suibili.web.http import create_app

    monkeypatch.setenv("SUIBILI_HOME", str(tmp_path))
    identity = AsyncMock()
    identity.dispatch.return_value = {"trusted": False, "logged_in": False}
    identity.authorize.return_value = "account-fake"
    identity.generation.return_value = "active"
    reviews = AsyncMock()
    reviews.dispatch.return_value = {"items": []}
    app = create_app(tmp_path, 21234, identity=identity, reviews=reviews)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN
    ) as browser:
        yield browser, identity, reviews


async def test_bundled_page_only_on_expected_host(browser):
    client, _, _ = browser
    page = await client.get("/")
    assert page.status_code == 200
    assert 'data-suibili="web"' in page.text and '<script type="module"' in page.text
    assert "unsafe-eval" not in page.text
    assert "no-store" in page.headers["cache-control"]
    policy = page.headers["content-security-policy"]
    assert "connect-src 'self'" in policy and "frame-ancestors 'none'" in policy
    nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
    assert f'nonce="{nonce}"' in page.text
    assert nonce not in (await client.get("/")).text
    assert (await client.get("/", headers={"host": "elsewhere.invalid"})).status_code == 403
    assert (await client.get("/api/review.execute")).status_code in (404, 405)
    assert (await client.get("/config.toml")).status_code == 404


async def test_origin_and_request_type_are_checked_even_for_login(browser):
    client, identity, _ = browser
    for headers in (
        {},
        {**HEADERS, "Origin": "https://example.org"},
        {**HEADERS, "Host": "example.org"},
        {**HEADERS, "X-SuiBili-Device": "broken"},
        {**HEADERS, "Content-Type": "text/plain"},
    ):
        response = await client.post("/api/auth.start", headers=headers, json={})
        assert response.status_code in (400, 403, 415)
    identity.dispatch.assert_not_awaited()
    out = await client.post("/api/auth.status", headers=HEADERS, json={})
    assert out.json() == {"trusted": False, "logged_in": False}
    identity.authorize.assert_not_awaited()


async def test_reject_unpaired_and_previous_session_even_if_browser_id_matches(browser):
    client, identity, reviews = browser
    for action in (
        "auth.logout",
        "review.execute",
        "access.update",
        "settings.update",
        "library.list",
    ):
        response = await client.post(
            "/api/" + action, headers={**HEADERS, "X-SuiBili-Session": "previous"}, json={}
        )
        assert response.json()["error"] == "SESSION_EXPIRED"
    identity.authorize.side_effect = SuiError("ACCESS_DENIED")
    assert (await client.post("/api/review.list", headers=HEADERS, json={})).status_code == 403
    reviews.dispatch.assert_not_awaited()
    identity.dispatch.assert_not_awaited()


async def test_deliver_to_correct_review_and_sanitize_errors(browser):
    client, identity, reviews = browser
    response = await client.post("/api/review.list", headers=HEADERS, json={})
    assert response.json() == {"items": []}
    assert reviews.dispatch.await_args.args[:3] == ("review.list", {}, "account-fake")
    reviews.dispatch.side_effect = ValueError("PRIVATE_MARKER")
    result = await client.post("/api/review.list", headers=HEADERS, json={})
    assert result.json() == {"error": "INTERNAL_ERROR"}
    assert "PRIVATE_MARKER" not in result.text
    assert (
        await client.post("/api/settings.register_command", headers=HEADERS, json={})
    ).status_code == 404


async def test_drop_old_response_on_change_and_reject_arbitrary_library_scopes(
    browser, monkeypatch
):
    client, identity, _ = browser
    result = AsyncMock(return_value={"items": [{"title": "secret-title"}]})
    monkeypatch.setattr("suibili.app.list_videos", result)
    assert (
        await client.post("/api/library.list", headers=HEADERS, json={"source": "history"})
    ).status_code == 400
    result.assert_not_called()
    identity.generation.side_effect = ["active", "switched"]
    response = await client.post("/api/library.list", headers=HEADERS, json={"target": 42})
    assert response.json() == {"error": "SESSION_EXPIRED"}
    assert result.await_args.kwargs["source"] == "favorites"


async def test_browser_review_has_its_own_sanitized_trace(tmp_path, browser):
    from suibili import diagnostics

    client, _, reviews = browser

    async def review(*_):
        with diagnostics.approval(tmp_path, "review_open", "b" * 32):
            return {"items": []}

    reviews.dispatch.side_effect = review
    response = await client.post("/api/review.open", headers=HEADERS, json={"id": "b" * 32})
    assert response.status_code == 200
    rows = diagnostics.recent(tmp_path)
    assert [row["source"] for row in rows] == ["web", "web"]
    assert "b" * 32 not in str(rows) and "a" * 64 not in str(rows)


async def test_library_cursor_reports_more_without_an_extra_read(browser, monkeypatch):
    client, _, _ = browser
    result = AsyncMock(return_value={"items": [], "next_cursor": "page-two"})
    monkeypatch.setattr("suibili.app.list_videos", result)
    response = await client.post("/api/library.list", headers=HEADERS, json={})
    assert response.json() == {"items": [], "next_cursor": "page-two", "has_more": True}
    result.assert_awaited_once()


async def test_library_preserves_adjacent_folder_ids_and_parses_only_decimal_targets(
    browser, monkeypatch
):
    client, _, _ = browser
    ids = [2**53, 2**53 + 1, 2**63 - 1]
    items = [{"media_id": fid, "media_count": 3} for fid in ids]
    listing = AsyncMock(return_value={"items": items})
    monkeypatch.setattr("suibili.app.list_videos", listing)

    async def library(**data):
        return await client.post("/api/library.list", headers=HEADERS, json=data)

    page = (await library()).json()
    assert page["items"] == [{"media_id": str(fid), "media_count": 3} for fid in ids]
    assert [row["media_id"] for row in items] == ids
    listing.return_value = {"items": [{"bvid": "BV1234567890", "duration_sec": 60}]}
    for target in [*ids, *map(str, ids)]:
        response = await library(target=target, cursor="page-two")
        assert response.status_code == 200
        assert response.json()["items"][0]["duration_sec"] == 60
        listing.assert_awaited_with(
            source="favorites", target=int(target), cursor="page-two", limit=40
        )
    listing.reset_mock()
    for target in (
        "",
        "0",
        "01",
        "+1",
        "-1",
        "1.0",
        "1e2",
        " 1",
        "1\n",
        "１２",
        "1_2",
        str(2**63),
        "1" * 100,
        2**63,
        0,
        -1,
        True,
        1.0,
        [],
    ):
        assert (await library(target=target)).json() == {"error": "INVALID_REQUEST"}
    listing.assert_not_called()
