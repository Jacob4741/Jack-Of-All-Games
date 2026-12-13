# Jack of All Games

**Version 1.8.0 · Hack Cats 2026**

[Play Jack of All Games](https://jackofallgames.vercel.app) · [Release history](https://github.com/Jacob4741/Jack-Of-All-Games/releases)

Jack of All Games is a browser-based card-game platform built to bring people together around familiar games, new challenges, and educational coaching. It brings 49 games, multiplayer rooms, tutorials, rankings, player statistics, achievements, and a community game studio into one application.

## Features

- Classic and expansion card games, including Spades, Hearts, Euchre, Hog It Pig It and Kings Corner.
- Multiplayer rooms with server-authoritative game rules and per-player private hands.
- Interactive tutorials, rules and rule-based Ask Jack coaching.
- Player accounts, match history, statistics, rankings and achievements.
- Community game studio for manually designing supported game variants.
- Browser speech synthesis for narration, where supported by the device.
- Optional AI coaching, generated games, external narration and blockchain receipts that are disabled by default.

## Architecture

| Component | Technology |
| --- | --- |
| Frontend | HTML, CSS and JavaScript |
| Backend and game engines | Python 3.12, FastAPI |
| Hosting | Vercel Hobby |
| Persistent accounts and history | Neon PostgreSQL |
| Shared room state | Upstash Redis |
| Production multiplayer transport | HTTP polling |
| Local development | SQLite and WebSockets |

The public deployment is at **https://jackofallgames.vercel.app**. The application runs without paid AI services. Its free-tier setup is intended for a personal, noncommercial project within each provider's usage limits; it is not unlimited hosting. Vercel Hobby does not charge for extra usage automatically. Review Neon and Upstash plan limits separately.

## Local development (Windows Anaconda Prompt)

Clone the repository or open your existing checkout, then use the repository root:

```bat
git switch main
git pull --ff-only origin main
conda activate decktogether
python -m pip install -r requirements.txt
if not exist .env copy .env.example .env
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

If the environment does not exist, first run `conda create -n decktogether python=3.12 -y`.

Open http://127.0.0.1:8000. Local development uses SQLite and WebSockets by default. Leave `DATABASE_URL` blank for local SQLite. Existing .env files are not overwritten; review settings and explicitly disable optional providers. Back up existing databases before switching environments.

## Deploy to Vercel

1. Import the repository into Vercel using FastAPI, the repository root and Python 3.12.
2. Connect Neon PostgreSQL and Upstash Redis on appropriate free-tier plans.
3. Configure the server-side environment variables below. Use separate databases and namespaces for preview testing rather than production player data.
4. Deploy from main and verify the health and readiness endpoints.

| Variable | Production setting |
| --- | --- |
| JACK_SERVERLESS | 1 |
| JACK_STATE_NAMESPACE | jack-v180-prod |
| JACK_DATABASE_PROVIDER | neon |
| DATABASE_URL | Neon pooled PostgreSQL connection URL |
| UPSTASH_REDIS_REST_URL | Upstash REST URL (or marketplace KV_REST_API_URL) |
| UPSTASH_REDIS_REST_TOKEN | Upstash REST token (or marketplace KV_REST_API_TOKEN) |
| JACK_REQUIRE_ACCOUNT | 1 |
| JACK_SECURE_COOKIE | 1 |
| FRONTEND_ORIGINS | Exact allowed HTTPS origins, comma-separated |
| ENABLE_GEMINI | false |
| ENABLE_MASTRA | false |
| ENABLE_ELEVENLABS | false |
| ENABLE_SOLANA | false |

Vercel deployment origins are also recognized through its runtime environment. Store real credentials only in ignored local .env files or the hosting provider's environment settings. Never put credentials into frontend/config.js.

## Optional integrations

All external AI and blockchain integrations are disabled by default. To enable one in a separate environment, explicitly set its feature flag and supply the appropriate server-side credentials.

- **Gemini:** ENABLE_GEMINI, GEMINI_API_KEY, GEMINI_MODEL.
- **Mastra:** ENABLE_MASTRA, Gemini enabled, MASTRA_URL or explicit endpoint variables. Keep the agent service's credentials and audio configuration independent.
- **ElevenLabs:** ENABLE_ELEVENLABS, ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID.
- **Solana:** ENABLE_SOLANA, SOLANA_ISSUER_KEYPAIR. Use Devnet only. Existing stored receipts can still be read with issuance disabled.

With optional integrations disabled, Ask Jack uses rule-based advice, the community studio supports manual validated designs, and narration uses the browser's speech synthesis where available.

## Verify and test

- [Configuration health](https://jackofallgames.vercel.app/api/health) reports version, transport, provider configuration and feature flags.
- [Database readiness](https://jackofallgames.vercel.app/api/ready) checks actual PostgreSQL and Redis connectivity.

From the repository root:

```bat
python -m pytest -q tests/test_v180_migration.py
node tests/test_table_controls_v172.cjs
```

The migration suite covers game-state serialization, feature gates and simulated HTTP room flows, with disposable Redis and PostgreSQL tests in GitHub Actions. Before a new production deployment, test independent-browser multiplayer, reconnects, completed matches, statistics, rankings and replays. Verify disabled providers receive no requests.

Room transactions use fenced Redis leases. Redis and PostgreSQL are not one atomic transaction; cross-store recovery and ranked settlement require care. HTTP polling consumes free-tier quotas. Health and readiness checks do not prove that every gameplay path has been tested.

## Data migration and backups

The PostgreSQL migration utility copies supported public jack_* tables and game_events (including logical Timescale rows) into a **new empty** ordinary PostgreSQL database. It recreates supported constraints and indexes and verifies row counts and full-row fingerprints before committing. Unsupported schema features fail closed.

Use a trusted machine and set JACK_SOURCE_DATABASE_URL and JACK_TARGET_DATABASE_URL in an ignored local .env file. Use direct connections suitable for bulk COPY.

```bat
python scripts/migrate_postgres.py
```

Review the inventory and secure backup first. Stop all writers to the old database and allow matches to finish before applying:

```bat
python scripts/migrate_postgres.py --apply --source-frozen
```

The source database is unchanged by the copy. Review pending event outbox entries and active ranked sessions at cutover. Live rooms and browser-only histories are not migrated, and users must sign in again after changing domains. Do not retire an old database until required data has been verified or securely backed up. A code deployment alone does not transfer existing accounts.

## Security and maintenance

Keep credentials, private keys, database files, exports and backups out of Git. Only blank configuration templates belong in the public repository. Enable GitHub secret scanning, push protection and dependency alerts when available. Use least-privilege credentials and revoke unused integration keys. Never share live database exports in a public issue or pull request.

The free Vercel address does not require purchasing a domain. A custom domain is optional and its registration or renewal may have separate costs.

## Project history

Created for Hack Cats 2026. Earlier versions explored AI coaching, speech generation, blockchain achievements and cloud analytics. Version 1.8.0 makes the core game platform independent of those paid integrations.

See [v1.8.0 release notes](RELEASE_NOTES/v1.8.0.md) for the migration and maintenance summary.
