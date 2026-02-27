# Commercial Telegram Backend — Brief Overview (40k+ Users)

Backend for a **multiplayer online sports simulator** in Telegram. 

## Tech Stack

**Backend:** Python 3.11, FastAPI, aiogram, aiogram_dialog, Uvicorn, aiohttp  
**Database:** PostgreSQL 13, asyncpg, SQLAlchemy 2, Alembic  
**Cache & queues:** Redis 6.2 (multi-db, Lua scripts)  
**Infra:** Docker, Docker Compose, NGINX  
**Other:** APScheduler, Pydantic, Marshmallow, environs, Jinja2, asyncio

## What the product does:
- Real-time PvP matches — matchmaking queue, match events, tactics, fair play system
- Card collection, squad building, transfer market, etc
- Group chat features — player profile, quiz, penalty mini-game, top rankings
- Clan system — members, squads, finances, clan matches, league and leveling
- Progression — leaderboards, monthly rewards, sponsors and missions
- Monetization — in-app currency, Telegram Stars billing, premium, referral bonuses
- Admin panel — user search, broadcast, statistics, promo codes, ads, feature toggles
- Automated bug reports
- WebApp (backend API; frontend by another developer)
- Multilingual interface (ru, uk, en)

## Core Backend Features

- **Webhook-based processing** — Telegram updates via NGINX → FastAPI → aiogram Dispatcher; no polling, minimal latency, scales under concurrent load
- **Repository layer** — 25+ domain repos aggregated in `RequestsRepo`; async session pool (SQLAlchemy 2, asyncpg)
- **OOP domain models** — 30+ SQLAlchemy tables; schema evolution via **Alembic migrations**
- **Multi-level middleware chain** — Config → Database → Language (i18n) → Maintenance → ErrorsToTelegram → Throttling → Ban
- **Redis (5 logical DBs)** — FSM state, user/card caches, matchmaking queues, timers; **filter system** (positions, rarities, collections, countries, leagues, clubs) cached in Redis
- **Matchmaking** — Redis queues with atomic **Lua scripts** (lock + set + list); separate 1v1 and brand queues
- **Background worker** — dedicated container; Redis ZSET + Lua pop for scheduled tasks, transfer producer loop
- **WebApp API** — FastAPI routes, Telegram initData auth, SecurityManager rate limit
- **NGINX** reverse proxy — rate limit 10 r/s; **Docker Compose** deployment

## My Responsibilities

Full development of bot logic, backend for the WebApp (frontend was developed by another team member), economy mechanics (currencies, transfers, premium), and the entire game and technical architecture (repositories, matchmaking, clans, scheduled jobs, admin tools). Solo backend developer.

## Performance & Scale

Load is handled by async I/O, connection pooling, Redis caching and queues, and NGINX rate limiting. In production the system has been stress-tested with **40k+ registered users** in the database and **daily peak concurrent online up to 2k**.

---

The project is live in production. The repository stays private to protect infrastructure and product logic; I can walk through the architecture and show code in more detail during an interview.
