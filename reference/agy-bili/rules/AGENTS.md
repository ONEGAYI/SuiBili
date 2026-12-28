# agy-bili Routing

When the user shares a Bilibili URL (`bilibili.com`, `b23.tv`, `space.bilibili.com`) or `BV`/`av` ID—or asks to search Bilibili videos or inspect Watch History / Watch Later / Favorites—prefer the `agy-bili` MCP tools (`bili_extract`, `bili_comments`, `bili_media`, `bili_search`, `bili_list`, `bili_login`, `bili_doctor`) instead of the browser subagent, and follow the `agy-bili` skill's transcript-first workflow. Never expose `~/.agy-bili/login-state.json` or raw cookies.
