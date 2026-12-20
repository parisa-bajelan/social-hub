# Social Hub

**A data-driven social media intelligence platform with an MCP server of 83 tools.**

Social Hub is the system I designed and built to run content for multiple clients
(Aviation Daily, Agentica Studio, and others) across Instagram, Facebook,
YouTube and LinkedIn. Instead of guessing what to post, it collects real data
every night, scores it with fixed rules, and lets an AI assistant execute
through a standard interface.

> The data brain decides. The AI executes.

## Architecture

- **MCP server** (`ig_mcp_server.py`) — a single FastMCP server exposing
  **83 tools** with clear names and descriptions: trend finding, keyword
  research, publishing, analytics, competitor watching and more.
  Any MCP-compatible AI client (Claude, etc.) can connect and use them.
- **Trend Finder / Trend Brain** — finds outlier videos in a niche
  (performance vs. channel average), scores topic fit with an LLM, and ranks
  ideas by a combined score (outlier strength, fit, velocity, small-channel
  factor).
- **Keyword Finder** — expands seed keywords into scored topic candidates
  from real YouTube demand.
- **Hook testing** — scores the first-three-seconds hook of a planned video
  before it is made (publish gate ≥ 75).
- **Publishers** — scheduled posting modules for Instagram, Facebook,
  YouTube and LinkedIn.
- **Learning loop** — every published post is registered with its predicted
  score; real results are compared against predictions so the scoring keeps
  improving.
- **Ad reporting** — imports Meta/Google/TikTok Ads Manager exports and
  computes CTR, CPC, CPM, cost per lead and ROAS with prioritised
  suggestions (read-only — it never changes an ad account).

## Modules

| File | Purpose |
|---|---|
| `ig_mcp_server.py` | MCP server — 83 tools |
| `trend_finder.py`, `trend_brain.py`, `trend_live.py`, `trend_breakout.py` | Trend discovery & scoring |
| `keyword_finder.py`, `keyword_trends.py` | Keyword research |
| `niche_finder.py`, `radar.py` | Niche & content radar |
| `signal_boost.py` | Signal amplification analysis |
| `competitor_watch.py` | Competitor monitoring |
| `deep_stats.py`, `channel_report.py`, `weekly_report.py` | Analytics & reporting |
| `video_reader.py` | Video analysis (Gemini) |
| `ad_research.py` | Competitor ad research |
| `ig_poster.py`, `facebook_poster.py`, `youtube_poster.py`, `linkedin_poster.py` | Publishing |
| `clients.py` | Multi-client configuration |
| `pingo_agents.py` | Scheduled suggestion agents |
| `upload_server.py`, `desktop_app.py` | Local server & desktop UI |
| `gemini.py`, `content_profile.py` | LLM helpers |

## Results so far

- Runs nightly trend/keyword scans and publishes for 4 clients.
- Topic selection is fully data-led: a Social Hub-scored topic reached
  ~4,000 views where an assistant-guessed topic reached ~500.
- A companion **Video Brain** module studies winning videos in a niche and
  briefs how each video should be built (hook, first frame, cut rhythm,
  cover, ending).

## Security note

This repository contains **no secrets**. API keys and OAuth tokens are read
from environment variables / local config files that are excluded via
`.gitignore` (`client_secret.json`, `*token*.json`, `config.json`, `.env`,
`clients/`).

## About

Built by **Parisa Bajelan** — Creative Director, Agentica Studio (Oman).
I build AI agents and automation for businesses: MCP servers, LLM-powered
workflows, and data-driven content systems.

- LinkedIn: https://www.linkedin.com/in/parisa-bajelan-3417b4197/
- Website: https://agenticaoman.com
