# Jack of All Games — v1.8.0 migration preview

This branch prepares the existing 49-game platform for Vercel Hobby, Upstash Redis and Neon PostgreSQL. The original game engines and interfaces remain in place. This is a migration candidate, not a verified production deployment.

## Local development (Windows Anaconda Prompt)

From the repository directory:

```bat
git fetch origin
git switch migration/v1.8.0-vercel
conda activate decktogether
python -m pip install -r requirements.txt
if not exist .env copy .env.example .env
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

If needed create the environment first: `conda create -n decktogether python=3.12 -y`.
Open http://127.0.0.1:8000. Local mode uses SQLite and the original WebSocket transport. An existing .env is not overwritten; add the settings from .env.example and turn optional providers off explicitly. For a clean local SQLite run, leave DATABASE_URL blank. Back up any existing local database before changing environments.

## Vercel preview (free-tier target, noncommercial use)

1. Create a free Neon PostgreSQL database for preview testing and a free Upstash Redis database; keep paid upgrades off.
2. Import Jacob4741/Jack-Of-All-Games into Vercel. Framework FastAPI, repository root, Python 3.12. Use this branch for a preview, not the existing production branch. Do not change DNS or shut down the previous host yet.
3. In project Settings > Environment Variables add:

| Variable | Preview value |
| --- | --- |
| JACK_SERVERLESS | 1 |
| JACK_STATE_NAMESPACE | jack-v180-preview |
| JACK_DATABASE_PROVIDER | neon |
| DATABASE_URL | Neon pooled PostgreSQL connection URL |
| UPSTASH_REDIS_REST_URL | Upstash REST URL |
| UPSTASH_REDIS_REST_TOKEN | Upstash REST token |
| JACK_REQUIRE_ACCOUNT | 1 |
| JACK_SECURE_COOKIE | 1 |
| FRONTEND_ORIGINS | exact HTTPS origins for the deployment; comma-separated |
| ENABLE_GEMINI | false |
| ENABLE_ELEVENLABS | false |
| ENABLE_MASTRA | false |
| ENABLE_SOLANA | false |

Vercel-generated deployment origins are also recognized through the runtime environment. Do not expose tokens in frontend/config.js or GitHub. Keep preview and production databases and state namespaces separate.

4. Deploy the branch. Check /api/health for version 1.8.0, HTTP room transport, Redis configuration and database provider. Configuration flags do not prove connectivity.
5. Register test accounts, play both classic and expansion games across independent browsers, reconnect, complete a ranked match, exercise tutorials, review statistics and replays, verify manual community design, test device narration, and check that no optional provider receives calls. Test simultaneous moves and cloud cold starts.

## Preserve existing player data

Keep the original PostgreSQL source and a secure backup. The migration utility copies public jack_* tables and game_events (including logical Timescale hypertable rows) into a **new empty** ordinary PostgreSQL database. It copies all columns including account identifiers, password hashes, statistics and receipts, recreates supported constraints and indexes, and compares row counts and full-row fingerprints before committing. Unsupported schema features fail closed; custom tables and nonpublic schemas need separate review.

On a trusted local machine, set JACK_SOURCE_DATABASE_URL and JACK_TARGET_DATABASE_URL in your ignored .env (use direct connections suitable for bulk COPY). Never send database credentials or private exports in chat or GitHub.

```bat
python scripts/migrate_postgres.py
```

Review the inventory and source backup. For the final copy, stop all writers to the old database and allow matches to finish. Then run:

```bat
python scripts/migrate_postgres.py --apply --source-frozen
```

This is a copy, not a move: the original database is unchanged. Verify results before assigning the populated Neon database to production. If there are pending event-outbox rows, review and drain them using the existing event ingestion utilities. Reconcile old active ranked sessions at cutover; live rooms and browser-only histories are not migrated. Users must sign in again when changing domain.

Use a distinct JACK_STATE_NAMESPACE=jack-v180-prod in production. Preview testing must never point at the production source. Do not cancel the old host until the production smoke tests, data verification, backup and rollback plan are complete.

## Optional paid integrations

All optional provider calls are disabled by default, even if credentials are accidentally present. Configure secrets only in server-side environment variables.

- Gemini: ENABLE_GEMINI=true plus GEMINI_API_KEY and GEMINI_MODEL.
- Mastra: ENABLE_MASTRA=true and Gemini enabled, with MASTRA_URL or the explicit endpoint variables. Keep its own remote credentials and audio settings controlled independently.
- ElevenLabs: ENABLE_ELEVENLABS=true plus ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID. Reuse the previous voice ID from your own saved configuration if desired; the template intentionally leaves it blank. Device speech synthesis is the default and depends on browser support.
- Solana: ENABLE_SOLANA=true plus SOLANA_ISSUER_KEYPAIR. Existing stored receipts remain readable with issuance disabled. Use Devnet only.
- Ask Jack has rule-based advice and reflection when external AI is off. The community game studio supports manual validated designs without a model.

## Domain

A Vercel-provided *.vercel.app address is free while the project is hosted. Request jackofallgames.vercel.app if available, or a similar project name. Keep jackofallgames.club by adding it in Vercel Domains and updating DNS at your registrar after verified cutover. Custom domain renewal is separate and may cost money; the Vercel address does not need a purchased domain.

## Verification and limitations

```bat
python -m pytest -q tests/test_v180_migration.py
node tests/test_table_controls_v172.cjs
```

The migration checks run on this branch through GitHub Actions. They exercise serialization, feature gates and a simulated HTTP room flow. Live Upstash, Neon, full multi-device/ranked and Vercel production tests remain mandatory before release. Redis serializes room transactions with a shared fenced lease, but Redis and PostgreSQL do not form a single atomic transaction; failures between stores require recovery testing, particularly ranked settlement. Polling uses free-tier quotas; large player counts or long-running rooms may exceed them. Free hosting is not unlimited, and no paid service or upgrade is required by this configuration. No production data has been copied by the code changes themselves.

Source and destination database backups are private. Do not commit .env files.
