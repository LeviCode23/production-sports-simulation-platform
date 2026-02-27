# Infrastructure & Architecture — Deep Dive

Detailed breakdown of the system internals: containers, data flow, middleware, database layer, Redis usage, background processing, WebApp API and match engine.

---

## 1. Deployment (Docker Compose)

```
┌──────────────────────────────────────────────────────────────────┐
│                     docker-compose.yml                           │
│                                                                  │
│  ┌────────────┐  ┌──────────────────┐  ┌──────────────────────┐  │
│  │   nginx    │  │       bot        │  │  scheduler_worker    │  │
│  │  reverse   │──│  FastAPI+aiogram │  │  background jobs     │  │
│  │  proxy     │  │  webhook+WebApp  │  │  transfers, bonuses  │  │
│  └────────────┘  └──────────────────┘  └──────────────────────┘  │
│                          │                       │               │
│                  ┌───────▼───────┐        ┌───────▼───────┐      │
│                  │  PostgreSQL   │        │    Redis      │      │
│                  └───────────────┘        └───────────────┘      │
└──────────────────────────────────────────────────────────────────┘
```

| Container | Role |
|-----------|------|
| **nginx** | Reverse proxy, TLS, per-IP rate limiting |
| **bot** | FastAPI app: webhook, WebApp routes, static, APScheduler, matchmaker loop |
| **scheduler_worker** | Background jobs: transfer producer, timer consumer, bonus handlers |
| **PostgreSQL** | Primary database, tuned for connection pooling and memory |
| **Redis** | Multi-DB cache, queues, FSM, timers; persistence enabled |

---

## 2. Request Flow

```
Telegram servers
       │
       │ POST /webhook
       ▼
┌─────────────┐     ┌──────────────────────────────────────────────┐
│    NGINX    │────▶│  FastAPI                                     │
│  rate limit │     │                                              │
└─────────────┘     │  /webhook → dp.feed_update(bot, update)      │
                    │         │                                    │
                    │         ▼                                    │
                    │  ┌─── Middleware Chain ───────────────────┐   │
                    │  │ 1. ConfigMiddleware                    │   │
                    │  │ 2. DatabaseMiddleware                  │   │
                    │  │ 3. LanguageMiddleware                  │   │
                    │  │ 4. MaintenanceMiddleware               │   │
                    │  │ 5. ErrorsToTelegramMiddleware          │   │
                    │  │ 6. ThrottlingMiddleware                │   │
                    │  │ 7. BanMiddleware                       │   │
                    │  └───────────────────────────────────────┘   │
                    │         │                                    │
                    │         ▼                                    │
                    │    Routers / Dialogs → RequestsRepo → DB/Redis│
                    └──────────────────────────────────────────────┘
```

---

## 3. Middleware Chain

Each middleware is a `BaseMiddleware` subclass. Registered on message and callback_query dispatchers in a specific order.

| # | Middleware | What it does |
|---|-----------|-------------|
| 1 | **ConfigMiddleware** | Injects app config into handler data |
| 2 | **DatabaseMiddleware** | Creates `RequestsRepo` with session pool and Redis factory; injects into handler data |
| 3 | **LanguageMiddleware** | Determines user language (Redis cache → DB fallback → default); supports ru, uk, en |
| 4 | **MaintenanceMiddleware** | Checks Redis maintenance flag; admins bypass, others receive a localized message |
| 5 | **ErrorsToTelegramMiddleware** | Catches unhandled exceptions, sends formatted traceback to admin chat with Redis-based dedup |
| 6 | **ThrottlingMiddleware** | Per-user rate limit with in-memory tracking; supports per-handler override |
| 7 | **BanMiddleware** | Blocks banned users via in-memory set synced from DB on startup |

---

## 4. Database Layer

### Engine & Pool

Async engine via `asyncpg`; session pool with configurable pool size and overflow. `expire_on_commit=False` for safe detached reads.

### Models (SQLAlchemy 2, OOP)

Base classes with auto table naming and timestamp mixin. 30+ models organized by domain:

| Domain | Models |
|--------|--------|
| Core | users, cards, card_types, card_collections, nationalities, leagues, clubs, countries |
| User game | user_cards, user_squad, hall_of_fame, world_league |
| Transfers | transfers, trade_history, limited_contract |
| Brands | brands, brand_members, brand_cards, brand_squads, brand_finances, brand_league, brand_matches, brand_transfer_list, brand_transfer_bids |
| Social | tg_chat, chat_user_game |
| System | sponsors, promo_codes, promo_code_activations, ad_links, ad_clicks, fair_play_violations |

### Migrations

Alembic with 39 migration files covering the full schema evolution.

---

## 5. Repository Layer

`RequestsRepo` — central aggregator. Accepts async session pool or a single session + `RedisFactory`. Each sub-repo works both inside middleware context and in the background worker.

```
RequestsRepo
 │
 ├─ Core:     users, cards, user_cards, user_squad, card_types,
 │            card_collections, nationalities, leagues, clubs, seed
 │
 ├─ Game:     world_league, trade_history, sponsors, transfers,
 │            limited_contracts
 │
 ├─ Brands:   brands, brand_members, brand_league, brand_cards,
 │            brand_squads, brand_transfer_list, brand_transfer_bids,
 │            brand_finances, brand_mail, brand_matches
 │
 └─ System:   promo_codes, ads, tasks, chats, fair_play_violations
```

Repos that need caching receive a Redis client for the relevant DB (USERS, CARDS, USER_CARDS, or ETC). Some receive the full `RedisFactory` to access multiple DBs internally.

---

## 6. Redis Architecture

### Multi-DB Layout

Five logical databases via `RedisFactory`:

| DB | Name | Purpose |
|----|------|---------|
| 0 | FSM | aiogram FSM state and dialog data |
| 1 | USERS | User profile cache (language, spins, premium) |
| 2 | USER_CARDS | User cards cache, promo data |
| 3 | CARDS | Filter data: card types, collections, leagues, clubs, nationalities |
| 4 | ETC | Maintenance flags, error dedup, matchmaking queues and locks, task timers, feature toggles, fair play penalties, brand mail |

### Lua Scripts

Two Lua scripts ensure atomicity for critical operations:

- **Matchmaking queue join** — atomically sets a user lock, adds to members set and pushes to queue list; prevents duplicates and race conditions
- **Worker task pop** — atomically reads all due items from a sorted set and removes them in one operation; no tasks lost or double-processed

---

## 7. Background Worker

Runs as a separate container (same image as bot).

```
scheduler_worker
 │
 ├─ transfers_producer_loop()     ← async task, periodic
 │   └─ enqueues pending transfer offers into Redis
 │
 └─ worker_loop()                 ← main loop, runs every minute
     ├─ process_scheduled_tasks()
     └─ process_due_bonuses()
          ├─ Lua pop due items from sorted set
          ├─ Group by bonus type
          └─ Dispatch to handlers (batched):
               ├─ free_agent_spin  → add spins, schedule next timer
               ├─ training_bonus   → update stamina/mood by training plan
               └─ transfer_offer   → process transfer offers
```

Each handler reads from Redis cache first, falls back to DB for misses, writes back to both.

---

## 8. Matchmaking System

```
User taps "Play"
       │
       ▼
Validation → squad completeness, stamina, mood, cooldown, fair play penalty
       │
       ▼
Atomic Lua join → lock + members set + queue list
       │
       ▼
matchmaker_loop() (background task)
       │  waits for players from queue
       ▼
MatchManager.start_match()
       │
       ▼
Match simulation: rounds with events
       ├─ Auto events: commentary, midfield play, crowd, referee error
       ├─ Decision events: 1-on-1 attack/defense, referee dispute
       └─ Goal events: position attack, penalty, corner, long shot
       │
       ▼
End: stats update, awards, stamina drain, fair play check, sponsor missions
```

Separate queues for 1v1 and brand matches. Reconciliation loop cleans stale entries on startup.

---

## 9. WebApp API

FastAPI routes served from the same bot container.

```
WebApp API
 │
 ├─ Card catalog       ← HTML (Jinja2) + JSON search with filters and pagination
 ├─ User collection    ← user's cards (auth required)
 ├─ Transfer actions   ← add to transfer list, break contract (auth required)
 │
 ├─ Filters API        ← positions, rarities, collections, countries,
 │                       nationalities, leagues, clubs
 │
 └─ Security
     ├─ Telegram initData validation (HMAC)
     ├─ In-memory rate limiter (SecurityManager) with background cleanup
     └─ Rate limit decorator on every route
```

---

## 10. Handlers & Dialogs

### Handlers (23 routers)

| Area | Routers |
|------|---------|
| Core | start, free agent, exclusive contracts |
| Matches | matchmaker, match state, surrender, invite match, selection menu |
| Economy | Telegram Stars billing, transfer offers, referrals, promo codes |
| Admin | admin panel, broadcast, ads, contracts, feature toggles, promo codes, statistics, logo moderation |
| Chat | profile, quiz, penalty, top, lifecycle |

### Dialogs (aiogram_dialog)

Multi-step interactive flows with state machines:

| Dialog | Purpose |
|--------|---------|
| Office | User home: squad signing, free agent, sponsors |
| Stadium | Match entry: play, brand match, squad check |
| Cards Collection | Browse all cards with filters |
| User Squad | View/edit squad, formations, training plans |
| Bank | In-app purchases |
| Brands | Full clan system: create, manage, finances, transfers, matches, tactics |
| Admin | User search, card management, statistics, star matches |

---

## 11. Services

| Service | Purpose |
|---------|---------|
| MatchManager | Orchestrates match rounds, events, goals, awards, stamina drain |
| BrandMatchSimulator | Tactics, moments, player ratings for brand-vs-brand matches |
| FairPlayService | Redis-based penalty system with escalating durations |
| SecurityManager | In-memory rate limiter for WebApp routes |
| func_status | Feature toggles synced via Redis |
| bug_reporter | Exception formatting + admin chat delivery with dedup |
| broadcaster | Mass message sending |
| brand_levels | Level progression and bonus calculation |
| brand_season_end | End-of-season reward distribution |
| league_rewards | Monthly world league rewards |

---

## 12. Startup Sequence

```
App startup
 │
 ├─ Load config from .env
 ├─ Initialize Redis clients (5 logical DBs)
 ├─ Load feature toggles from Redis
 ├─ Create async DB engine and session pool
 ├─ Load banned user IDs into memory
 ├─ Initialize Bot and Dispatcher
 ├─ Register middleware chain (outer + inner)
 ├─ Include all routers and dialog flows
 ├─ Start APScheduler
 ├─ Notify admins
 ├─ Reconcile stale matchmaking entries
 ├─ Launch matchmaker loop (background task)
 └─ Set Telegram webhook (delayed, after endpoint is ready)
```
