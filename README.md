# Trading CRM backend

A mini trading CRM backend in Flask: users and their MetaTrader 5 broker accounts,
trade history synced from MT5 into MySQL without duplicates, a commission engine at
$5 per lot, and live market data plus commission notifications over WebSockets. The
bonus task is included: a master-slave trade copier.

**Runs without MetaTrader installed.** `MT5_MODE=mock` (the default) swaps in a
simulated MT5 terminal, so everything below works on any OS. `MT5_MODE=live` uses the
official `MetaTrader5` package against a real terminal on Windows.

| Requirement | Where |
|---|---|
| Flask app, Flask-SQLAlchemy, MySQL | `app/__init__.py` (app factory), `app/models/`, `migrations/` |
| Users, broker accounts, trades, commissions | `app/models/` |
| Create user, list users, add broker account, sync trades, commission APIs | `app/routes/` |
| Connect to MT5, fetch history, store, avoid duplicates | `app/services/mt5/`, `app/services/trade_sync_service.py` |
| Subscribe to symbols, broadcast every second | `app/sockets/events.py`, `app/live_data/market_feed.py` |
| $5 per lot commission engine | `app/services/commission_service.py` |
| `commission_created` WebSocket event | `app/sockets/notifications.py` |
| Periodic sync + commission worker | `app/workers/` |
| **Bonus:** master-slave trade copier | `app/services/trade_copier.py`, `app/workers/copier_worker.py`, `app/routes/copy_links.py` |

---

## Quick start (mock mode, no MetaTrader needed)

Needs Python 3.11+ and Docker (for MySQL).

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

cp .env.example .env                 # defaults work as they are (see the note below)
docker compose up -d mysql           # MySQL 8.4 on 127.0.0.1:3307
flask --app run db upgrade           # create the tables

python run.py                        # http://127.0.0.1:5000
```

Then, in another terminal:

```bash
curl -X POST localhost:5000/api/users -H "Content-Type: application/json" \
     -d '{"name": "Asha Verma", "email": "asha@example.com"}'

curl -X POST localhost:5000/api/users/1/broker-accounts -H "Content-Type: application/json" \
     -d '{"login": 5012345, "password": "demo", "server": "Demo-Server"}'
```

Within one worker cycle (60 s by default, `SYNC_INTERVAL_SECONDS`) the simulated
account's history is synced and its commissions are created. To do it immediately:

```bash
curl -X POST localhost:5000/api/broker-accounts/1/sync
curl -X POST localhost:5000/api/commissions/calculate
curl localhost:5000/api/users/1/commissions/summary
```

Open **http://127.0.0.1:5000/** for a small browser client that subscribes to symbols,
shows prices updating every second, and lists `commission_created` events as they happen.

**About `FERNET_KEY` in mock mode:** it can stay empty. A key is then generated once and
kept in `instance/fernet.key` (git-ignored), so the server, the CLI commands and every
restart share it. Live mode refuses to start without an explicit `FERNET_KEY`.

## Live mode (a real MT5 terminal)

1. Windows, with the MetaTrader 5 terminal installed, running, and logged in to a demo
   account (any broker's demo, or MetaQuotes-Demo).
2. In `.env`: `MT5_MODE=live`, a `FERNET_KEY` (live mode refuses to start without one),
   and optionally `MT5_TERMINAL_PATH`.
3. Add the broker account through the API with its real login, password and server name.
   The password is encrypted before it is stored and is never returned by the API.

---

## Architecture

```
app/
  __init__.py        create_app(): config, extensions, MT5 client, routes, sockets, CLI
  config.py          every setting comes from the environment
  extensions.py      db, migrate, socketio
  models/            User, BrokerAccount, Trade, Commission, CopyLink, CopiedPosition
  routes/            REST blueprints (thin: parse input, call a service, return JSON)
                     simulator.py: trade by hand on the simulated terminal (mock mode only)
  services/          business logic
    mt5/             Mt5Client interface, RealMt5Client (MetaTrader5), FakeMt5Client
    trade_copier.py  the bonus trade copier
  workers/           the periodic sync + commission job, and the copier loop
  live_data/         MarketFeed: subscriptions and the 1-second broadcaster
  sockets/           Socket.IO event handlers and notifications
  utils/             errors, validation (pydantic), encryption, time
  static/demo.html   browser client for the WebSocket feed
migrations/          Alembic (Flask-Migrate)
tests/               166 tests
run.py               entry point: app + background loops + HTTP/WebSocket server
```

```
 REST client --> routes --> services --> models --> MySQL
                               |
                               +--> Mt5Client --> RealMt5Client --> MT5 terminal (Windows)
                                              +-> FakeMt5Client (mock mode, tests)

 sync worker (every N s):  sync_all --> calculate_commissions --> commission_created
 market feed (every 1 s):  get_tick per subscribed symbol --> market_data to that symbol's room
 copier (every 2 s):       master positions vs slave copies --> open / close copies --> copier_update
```

**Everything depends on the `Mt5Client` interface, never on the MetaTrader5 package.**
That is what makes the project testable, runnable on Linux and macOS, and reviewable
without a broker account. The package is imported lazily, only in live mode.

---

## Database design

| Table | Key columns | The rule that matters |
|---|---|---|
| `users` | `name`, `email` | `email` unique (stored lower case) |
| `broker_accounts` | `user_id`, `login`, `server`, `password_encrypted`, `is_active`, `last_synced_at`, `last_sync_status`, `last_sync_error` | unique `(login, server)`; password encrypted at rest |
| `trades` | `broker_account_id`, `deal_ticket`, `symbol`, `side`, `entry`, `volume`, `price`, `profit`, `executed_at` | **unique `(broker_account_id, deal_ticket)`**: the duplicate guard |
| `commissions` | **`trade_id`**, `broker_account_id`, `lots`, `rate_per_lot`, `amount` | **unique `trade_id`**: one commission per trade |
| `copy_links` | `master_account_id`, `slave_account_id`, `volume_multiplier`, `is_active`, `copying_since`, `last_run_status` | unique `(master, slave)`; CHECK master is not the slave and the multiplier is above 0 |
| `copied_positions` | `copy_link_id`, `master_position_id`, `slave_position_id`, `status`, `reason`, `master_volume`, `slave_volume`, `multiplier`, `attempts` | **unique `(copy_link_id, master_position_id)`**: a master position is copied at most once per link |

- **A trade is an MT5 deal.** MT5 has orders (requests), deals (executions) and positions
  (what is open). A deal is what was actually traded, so it is what a commission is
  charged on, and its ticket is a stable id for de-duplication.
- **Money and quantities are `DECIMAL`, never float.** Values from MT5 (floats) go through
  `Decimal(str(x))`, so `0.1` is stored as exactly `0.10`.
- **The commission rate is stored on each row**, so changing `COMMISSION_PER_LOT` later
  does not silently rewrite past charges.
- **Times are UTC.** MT5 reports deal times on the broker server's clock;
  `MT5_SERVER_UTC_OFFSET_HOURS` converts them.
- Foreign keys cascade on delete; indexes on `trades(broker_account_id, executed_at)`,
  `trades.symbol`, and the foreign keys.

---

## REST API

All bodies are JSON. List endpoints take `limit` (1-100, default 20) and `offset`.

| Method | Path | Purpose | Success |
|---|---|---|---|
| POST | `/api/users` | Create a user `{name, email}` | 201 + `Location` |
| GET | `/api/users` | List users | 200 |
| GET | `/api/users/<id>` | A user with their broker accounts | 200 |
| POST | `/api/users/<id>/broker-accounts` | Add an MT5 account `{login, password, server}` | 201 + `Location` |
| GET | `/api/users/<id>/broker-accounts` | A user's accounts | 200 |
| GET | `/api/broker-accounts/<id>` | One account, with its last sync status | 200 |
| POST | `/api/broker-accounts/<id>/sync` | Sync this account's trades from MT5 now | 200 |
| POST | `/api/trades/sync` | Sync every active account now | 200 |
| GET | `/api/trades` | Trades; filters `broker_account_id`, `symbol` | 200 |
| POST | `/api/commissions/calculate` | Charge every uncharged trade; optional `{broker_account_id}` | 200 |
| GET | `/api/commissions` | Commissions; filters `user_id`, `broker_account_id` | 200 |
| GET | `/api/users/<id>/commissions/summary` | Count, total lots and total amount | 200 |
| GET | `/api/broker-accounts/<id>/positions` | The account's open positions, read live from MT5 | 200 |
| GET | `/api/health` | Database and MT5 status (503 when degraded) | 200 |

**Trade copier (bonus)**

| Method | Path | Purpose | Success |
|---|---|---|---|
| POST | `/api/copy-links` | Copy one account onto another `{master_account_id, slave_account_id, volume_multiplier}` | 201 + `Location` |
| GET | `/api/copy-links` | Links; filters `master_account_id`, `slave_account_id` | 200 |
| GET | `/api/copy-links/<id>` | One link, with its last run's status | 200 |
| PATCH | `/api/copy-links/<id>` | Pause or resume `{is_active}`, or change `{volume_multiplier}` for new copies | 200 |
| POST | `/api/copy-links/<id>/run` | Run the copier for this link now | 200 |
| GET | `/api/copy-links/<id>/positions` | What it copied; filter `status` | 200 |
| POST | `/api/simulator/accounts/<id>/positions` | Mock mode only: open a position by hand `{symbol, side, volume}` | 201 |
| POST | `/api/simulator/accounts/<id>/positions/<ticket>/close` | Mock mode only: close it, or part of it `{volume}` | 200 |

A sync answers with what it did:

```json
{"broker_account_id": 1, "status": "ok", "fetched": 7, "inserted": 6,
 "skipped_existing": 0, "skipped_non_trade": 1, "error": null,
 "synced_until": "2026-12-19T10:13:34Z"}
```

### Errors

Every error has the same shape, and clients branch on `code`:

```json
{"error": {"code": "validation_failed", "message": "The request body is invalid.",
           "details": [{"field": "email", "message": "value is not a valid email address: ..."}]}}
```

| Status | `code` | When |
|---|---|---|
| 400 | `bad_request` | body missing or not a JSON object |
| 404 | `not_found` | unknown user, account or route |
| 405 | `method_not_allowed` | wrong HTTP method |
| 409 | `conflict` | duplicate email or account, or a sync already running |
| 422 | `validation_failed` | a field is invalid or unknown (unknown fields are rejected, not ignored) |
| 422 | `order_rejected` | the simulated trade server refused a simulator order (unknown symbol, bad volume) |
| 502 | `mt5_login_failed` / `mt5_error` | the terminal rejected the login or the request |
| 503 | `mt5_unavailable` | the terminal cannot be reached |
| 500 | `credentials_unreadable` | a stored broker password cannot be decrypted with the current key |
| 500 | `internal_error` | anything unexpected; logged server-side, no internals in the response |

---

## WebSocket API (Socket.IO)

Connect to the same host and port with any Socket.IO client.

**Client to server**

| Event | Payload | Effect |
|---|---|---|
| `subscribe` | `{"symbols": ["EURUSD", "XAUUSD"]}` | join those symbols' rooms (unknown symbols are rejected) |
| `unsubscribe` | `{"symbols": ["EURUSD"]}`, or `{}` for all | leave them |
| `subscribe_commissions` | `{"user_id": 1}`, or `{}` for every user | receive `commission_created` |
| `subscribe_copier` | `{"copy_link_id": 1}`, or `{}` for every link | receive `copier_update` |

**Server to client**

| Event | Payload |
|---|---|
| `connected` | `{"sid": "..."}` |
| `subscribed` | `{"symbols": [...]}`, the current subscriptions |
| `market_data` | `{"symbol": "XAUUSD", "bid": 2348.63, "ask": 2348.88, "spread": 0.25, "time": "2026-12-19T10:13:40Z"}`, every second |
| `market_data_error` | `{"symbol", "error"}` when the terminal is unreachable |
| `commission_created` | `{"id", "trade_id", "broker_account_id", "user_id", "symbol", "lots", "rate_per_lot", "amount", "currency", "created_at"}` |
| `copier_update` | `{"action", "copy"}`: `action` is `opened`, `partially_closed`, `closed`, `adopted`, `skipped`, `failed` or `close_failed`; `copy` is the `copied_positions` row |
| `commissions_subscribed`, `copier_subscribed` | `{"scope": ...}`, confirming a subscription |
| `subscription_error` | `{"error": "..."}` |

**One broadcaster, not one per client.** A single loop reads each *subscribed* symbol's
price once per second and emits it to that symbol's room. A thousand clients watching
EURUSD cost one MT5 read per second, not a thousand.

---

## MT5 integration

- **De-duplication, three layers deep.** (1) Each sync re-reads a window that overlaps the
  previous one by `SYNC_OVERLAP_MINUTES`, so a deal that reached the terminal late is
  still caught. (2) Tickets already stored are skipped. (3) The unique key
  `(broker_account_id, deal_ticket)` rejects anything that slips through, for example two
  processes syncing the same account at once; the sync then re-reads and retries once.
- **Progress only moves forward on success.** `last_synced_at` is updated in the same
  commit as the trades, so a failed sync is retried from the same point.
- **Only real trades are stored.** Balance, credit and other non-trade deals are counted
  as `skipped_non_trade`.
- **One lock around the terminal.** The MetaTrader5 package holds one global connection
  per process, and a terminal is logged in to one account at a time. Every call goes
  through one lock, and "log in, then read history" happens under a single hold, so
  another thread cannot switch accounts in between.
- **Failures are classified.** Terminal unreachable: `Mt5Unavailable` (503, and the
  worker skips the cycle). Login rejected: `Mt5LoginFailed`. A stored password that no
  longer decrypts: `credentials_error`. Both are recorded on that account, and the other
  accounts still sync. Anything else: `Mt5Error` (the connection is reset so the next
  call reconnects).
- **Passwords** are encrypted with Fernet (`FERNET_KEY`), never logged, and never
  returned. `Credentials` hides the password from its own `repr`.

## Commission engine

- `amount = lots x COMMISSION_PER_LOT`, rounded half up to the cent, in `DECIMAL`.
- **Idempotent.** It only looks at trades with no commission yet, and the unique key on
  `commissions.trade_id` makes a double charge impossible even with concurrent runs.
- **`commission_created` is emitted only after the commit**, so nobody is told about a
  charge that was then rolled back.
- **Assumption: what counts as a lot traded.** The default `COMMISSION_BASIS=per_deal`
  charges every buy or sell deal, so opening and closing one lot counts as two lots
  traded. `COMMISSION_BASIS=opening_only` charges only opening deals, one charge per round
  trip. Brokers do both, so it is a setting rather than a hard-coded choice.

## Background worker

Started by `run.py` (not by `create_app`, so migrations and tests never start threads).
Every `SYNC_INTERVAL_SECONDS` it syncs all active accounts, then calculates commissions.
Both steps are idempotent, so a cycle can safely run at any time; one failing cycle is
logged and the loop carries on. The same work is available on demand:

```bash
flask --app run sync-trades              # one sync + commission cycle
flask --app run calculate-commissions
flask --app run seed-demo                # a demo user and account
flask --app run copy-trades              # one copier pass (live mode; see the copier section)
```

The trade copier has its own loop, every `COPIER_INTERVAL_SECONDS` (2 s), described below.

---

## Testing

```bash
pytest                                                     # in-memory SQLite, about 6 s
TEST_DATABASE_URL="mysql+pymysql://crm:crm@127.0.0.1:3307/trading_crm_test" pytest   # real MySQL
```

166 tests, all passing on SQLite and on MySQL 8.4, on Windows with Python 3.14 and on Linux
with Python 3.11. They cover the APIs and their errors, sync de-duplication (re-sync,
overlap, late deals, concurrent sync), the commission rules and idempotency, the
WebSocket events, the workers, the trade copier (every rule below, crash recovery
included), and `RealMt5Client` itself, orders included, driven by a stand-in for the
MetaTrader5 module so it is tested without a terminal.

## Configuration

See `.env.example`. The main settings:

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | MySQL on 127.0.0.1:3307 | SQLAlchemy URL |
| `MT5_MODE` | `mock` | `mock` or `live` |
| `MT5_TERMINAL_PATH` | unset | path to `terminal64.exe` (live) |
| `MT5_SERVER_UTC_OFFSET_HOURS` | `0` | broker server clock minus UTC |
| `FERNET_KEY` | unset | encryption key for broker passwords; required in live mode, generated into `instance/fernet.key` in mock mode |
| `COMMISSION_PER_LOT` | `5.00` | dollars per lot |
| `COMMISSION_BASIS` | `per_deal` | `per_deal` or `opening_only` |
| `SYNC_INTERVAL_SECONDS` | `60` | worker period |
| `SYNC_OVERLAP_MINUTES` | `10` | how far each sync re-reads into the previous window |
| `SYNC_INITIAL_LOOKBACK_DAYS` | `30` | history fetched on an account's first sync |
| `MARKET_DATA_INTERVAL_SECONDS` | `1` | broadcast period |
| `REDIS_URL` | unset | Socket.IO message queue, needed only if events are emitted from another process |
| `COPIER_ENABLED` | `true` | run the trade copier loop (with no copy links it does nothing) |
| `COPIER_INTERVAL_SECONDS` | `2` | copier period |
| `COPIER_MAGIC` | `7300001` | magic number on every copy order, so the copier recognises its own positions |
| `COPIER_MAX_DELAY_SECONDS` | `300` | master positions older than this are not copied |
| `COPIER_MAX_ATTEMPTS` | `3` | tries per master position before a refused copy order is given up |

---

## Assumptions and limitations

- **One terminal serves every account.** The MetaTrader5 package connects a process to one
  terminal, logged in to one account at a time, so accounts are synced one after another.
  For many accounts I would run several terminals, each with its own worker process,
  coordinated through the Redis message queue.
- **Market data comes from whichever account the terminal is logged in to.** Prices are
  the broker's, not the account's, so this does not matter for display.
- **No authentication on the API or sockets.** It is outside the assignment's scope; the
  `user:<id>` rooms show where a token check would go.
- **The built-in server is used.** Flask-SocketIO's threading mode serves through Werkzeug,
  which is fine for this assignment. When a WebSocket client disconnects it may log one
  harmless `Bad request syntax` line. In production I would put the API on Linux behind
  gunicorn and keep only a thin MT5 bridge on the Windows machine.
- **Deals, not positions.** The CRM stores executions. Open positions are read live from
  MT5 (`GET /api/broker-accounts/<id>/positions`), not stored.

## Bonus: master-slave trade copier

Copies every new position opened on a master account onto one or more slave accounts, at
a volume multiplier, and keeps each copy in step with its master position until it closes.

### Try it (mock mode)

With the server running and user 1 with broker account 1 from the quick start:

```bash
# A second account, and a link: account 2 copies account 1 at half the volume
curl -X POST localhost:5000/api/users -H "Content-Type: application/json" \
     -d '{"name": "Ravi Iyer", "email": "ravi@example.com"}'
curl -X POST localhost:5000/api/users/2/broker-accounts -H "Content-Type: application/json" \
     -d '{"login": 5012346, "password": "demo", "server": "Demo-Server"}'
curl -X POST localhost:5000/api/copy-links -H "Content-Type: application/json" \
     -d '{"master_account_id": 1, "slave_account_id": 2, "volume_multiplier": 0.5}'

# Let the copier make its first run on the new link (it runs every 2 seconds).
# Positions already open on the master at that run are not copied, so a trade
# opened sooner would be skipped as opened_before_link.
sleep 3

# Trade on the master as its trader would (simulator endpoint, mock mode only)
curl -X POST localhost:5000/api/simulator/accounts/1/positions -H "Content-Type: application/json" \
     -d '{"symbol": "XAUUSD", "side": "buy", "volume": 1}'

# After the copier's next run the slave holds 0.50 lots of XAUUSD
sleep 3
curl localhost:5000/api/broker-accounts/2/positions
curl localhost:5000/api/copy-links/1/positions

# Close part of the master position, then the rest: the copy follows each time.
# <ticket> is the "ticket" from the response that opened the position.
curl -X POST localhost:5000/api/simulator/accounts/1/positions/<ticket>/close \
     -H "Content-Type: application/json" -d '{"volume": 0.4}'
curl -X POST localhost:5000/api/simulator/accounts/1/positions/<ticket>/close
```

On http://127.0.0.1:5000/, **Listen for the trade copier** shows each `copier_update` as it happens.

### How it works

Every `COPIER_INTERVAL_SECONDS`, for each link, the copier reads the master's open positions
and the slave's, and fixes the difference:

| On the master | On the slave |
|---|---|
| a new position | open a copy: master volume x multiplier, rounded down to the symbol's lot step |
| part of a position closed | close the same share of the copy |
| a position closed | close the copy |

- **It compares states, it does not replay events.** So a run is idempotent (a second run
  in a row changes nothing), and after downtime the copier catches up by itself: whatever
  it missed is just more difference to fix. Closes run before opens, so exposure goes down
  before it goes up.
- **Nothing is copied twice, three layers deep.** (1) The unique key
  `(copy_link_id, master_position_id)`, and the row is committed as `pending` *before* the
  order is sent: claim first, then act. (2) Every copy order carries the copier's magic
  number and a tag in its comment, `cp<link>:<master position>`. If the process dies after
  sending an order but before saving the result, the next run finds the tagged position on
  the slave and **adopts** it instead of opening a second one. (3) An account is a master or
  a slave, never both, and master positions carrying the copier's magic number are ignored,
  so copies are never copied again: no chains, no loops.
- **Safety rules.** Positions already open when a link starts are not copied
  (`opened_before_link`), nor are positions older than `COPIER_MAX_DELAY_SECONDS`
  (`too_old`): the copier follows new trades, it does not jump into running ones at a worse
  price. Volumes round down, so a copy never carries more risk than the multiplier says; a
  copy below the minimum lot is skipped. A copy that disappears from the slave (closed by
  hand, stopped out) is not reopened. A refused order is retried up to
  `COPIER_MAX_ATTEMPTS` times.
- **Pausing** (`PATCH {"is_active": false}`) stops new copies, but existing copies still
  follow their master's closes, so nothing is left open by accident.
- **The multiplier is stored on each copy**, like the commission rate, so changing a link's
  multiplier affects new copies only.
- **Copies are ordinary trades.** Their deals reach the CRM through the normal trade sync,
  and commissions are charged on them like on any other trade.
- **Everything is visible.** `copied_positions` keeps a row per master position with its
  `status` (`pending`, `open`, `closed`, `skipped`, `failed`) and `reason`; each link keeps its
  last run's status; every change is pushed as a `copier_update` WebSocket event.

### Running it live, and its limits

- The orders go through `order_send` as market orders (`TRADE_ACTION_DEAL`), with the
  filling type the symbol accepts and a maximum slippage of 20 points. **Algo Trading must
  be enabled in the terminal**, or every order is refused (retcode 10027).
- **The live trading code is tested against a stand-in for the MetaTrader5 module, not
  against a real broker.** Try it on demo accounts first.
- **One terminal, switching logins.** Like the sync, each step logs in and acts under one
  lock. Fine for a few accounts; switching costs about a second each time. At scale I would
  run one terminal per account, each driven by its own process, or put the copying inside
  the master's terminal as an MQL5 Expert Advisor for sub-second latency.
- **Hedging accounts.** On a netting account, positions on one symbol merge, so copies
  follow the master's reductions only, not additions.
- **Same symbol names on both servers.** No mapping of suffixes like `EURUSD.m`.
- **Stop loss and take profit are not copied.** The copy closes when its master closes,
  within one copier cycle.
- **The age check relies on `MT5_SERVER_UTC_OFFSET_HOURS`** being right for the broker.
- **One copier process at a time.** The unique key stops two processes from claiming the
  same position, but recovering an interrupted claim assumes a single copier.

## How this was built

Designed and written with the help of an AI coding assistant. Every design decision above
is mine to explain, and I can walk through any part of the code.
