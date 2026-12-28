---
name: agy-bili
description: Read Bilibili videos cleanly without hitting logged-out 30s preview or comment walls. Use whenever the user shares a bilibili.com link, b23.tv short link, or BV/av video ID to summarize content, search transcripts, inspect latest comments for gotchas, or examine specific video moments via keyframes/clips/audio.
---

# AGY Bili Reader Playbook (Transcript First, On-Demand Vision)

Follow this layered reading workflow to maximize accuracy while saving 90%+ multimodal token quota:

## 0. Visual Sidebar Workbench (Antigravity Auxiliary Pane)
- When the user wants to scan a Bilibili QR code visually, browse their Watch History / Watch Later / Favorites cards, preview danmaku-peak storyboards, or export Obsidian Markdown notes interactively, surface the clickable sidecar pill:
  - [AGY Bili](sidecar://agy-bili/bili_pane/)

## 1. Transcript First (`bili_extract`)
- Always start by calling `bili_extract(url=...)` (works with `b23.tv` short links, full URLs, mobile share text, bare `BV...` IDs, and `?p=2` multi-part selectors).
- For long videos (>20 min) when the user only wants a high-level summary, pass `overview=True` first; for full structured notes, follow `transcript.next_cursor` page by page until `null`.
- For targeted questions ("what did they say around 35:00?" or "did they mention virtual cards?"), use `at_time="35:00"` or `query="虚拟卡"`.

## 2. Check Login State Only If Restricted
- If `bili_extract` reports missing AI subtitles because `logged_in=false`, or `bili_comments` lacks recent replies:
  1. Call `bili_login(action="start")`.
  2. Show the user the local `qr_image_path` (or terminal command `agy-bili login`) so they can scan with the Bilibili mobile app.
  3. After they confirm on their phone, call `bili_login(action="poll")`. Credentials and `refresh_token` are stored locally at `~/.agy-bili/login-state.json` and auto-refresh silently without repeated scans.
  4. **Never** print or copy `login-state.json` or raw cookies into chat, logs, or repositories.

## 3. Comments Radar (`bili_comments`)
- For tutorials, product reviews, software guides, or offers/promotions, also call `bili_comments(url=..., sort="latest", limit=15)` (and `sort="hot"` if helpful) to catch real-world updates like "this method stopped working" or "watch out for step 3".

## 4. On-Demand Visuals & No-Subtitle Audio (`bili_media` + Native `read_file`)
- **No subtitles available**: Call `bili_media(url=..., mode="audio")` to extract a lightweight `.m4a` audio file, then inspect it natively with `read_file(Path=..., AudioOptions=...)` (no local Whisper install required).
- **Highlight-aware visual scan (`mode="peaks"`)**: Call `bili_media(url=..., mode="peaks", count=6)` to analyze the video's danmaku density curve (boosting study/highlight cues like 截图 / 记笔记 / 总结 / 高能) and stitch the 6 highest-engagement moments into one ~130 KB contact sheet with peak ranks and sample danmaku.
- **Evenly spaced visual scan (`mode="storyboard"`)**: Call `bili_media(url=..., mode="storyboard", count=6)` to stitch 6 evenly spaced, timestamp-labeled frames into ONE contact-sheet JPG, inspect it with `read_file`, then zoom into exact timestamps using `mode="frames"`.
- **Charts, slides, forms, or code at known timestamps**: Call `bili_media(url=..., mode="frames", timestamps=["03:20", "05:45"])` (or `mode="clip", start_time="03:15", duration_sec=30` for motion/steps), then inspect the returned local image/video path with `read_file`.
- Only call `bili_danmaku` when the user explicitly asks about audience reactions or bullet comments.

## 5. Discovery & Feeds (`bili_search`, `bili_list`)
- Use `bili_search(keyword=..., sort="latest"|"views"|"relevance")` when the user asks you to find tutorials, reviews, or discussions on Bilibili, then drill into top hits with `bili_extract` + `bili_comments(sort="latest")`.
- Use `bili_list(source="history")` to find videos the user just watched on Bilibili without needing them to paste a link, `bili_list(source="toview")` to triage Watch Later, `bili_list(source="fav")` to browse Favorite folders (pass `target=<media_id>` for videos inside a folder), or `bili_list(source="user", target=<uid_or_space_url>)` for an UP's recent uploads.

## 6. Diagnostics
- If any call fails unexpectedly, run `bili_doctor()` to check login status, WBI signing reachability, and FFmpeg availability.
