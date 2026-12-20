# Code Implementation — HA-Agy-Bridge

## Mappa dei moduli

- `backend/src/ha_agy_bridge/`
  - `config.py`: caricamento configurazione (`options.json` + env override), generazione `api_key` (`0600`), `build_agy_env()`, `validate_model()`, `terminate_process_group()`.
  - `agy_server.py`: ciclo di vita `AgyServerManager` (`STOPPED`/`RUNNING`).
  - `warm_pool.py`: pool `WarmPool` di slot caldi `stream-json`, parsing eventi `init`/`step_update`/`result` (incluso payload annidato `payload["result"]` di `agy 1.6.1`) e gestione errori/429.
  - `tool_adapter.py`: conversione messaggi OpenAI -> prompt e parsing streaming tool call.
  - `auth.py`: `AuthManager` (`login --status`, `login --no-browser`, `logout`, `models` con split `(?:\t|\s{2,})`, `usage`).
  - `updater.py`: `UpdaterManager` (`releases.json` -> `latest.cli.version`, backup atomico, rollback, skip restart se non autenticato).
  - `api_openai.py`: FastAPI OpenAI-compatible (`:8000`).
  - `api_ingress.py`: FastAPI Ingress UI (`:8099`) con TTL sessioni standalone (`24h`, `time.monotonic()`).
  - `discovery.py`: broadcaster mDNS/Zeroconf (`_ha-agy-bridge._tcp.local.`).
  - `main.py`: orchestrazione asyncio di uvicorn (`:8000` + `:8099`), update policy e discovery.
- `ha_agy_bridge/`: manifest add-on (`config.yaml`), `Dockerfile` (Debian Bookworm, utente `agy:agy`), `rootfs/usr/src/app/run.sh`.
- `custom_components/ha_agy_bridge/`: integrazione Home Assistant (config flow, Zeroconf, client).
- `tests/`: suite pytest asyncio con binari fake `agy` reali (`test_warm_pool.py`, `test_tool_adapter.py`, `test_updater.py`, `test_api_openai.py`, `test_api_ingress.py`, `test_ha_integration.py`).

## Invarianti di sicurezza e runtime

- Ogni subprocess `agy` riceve solo la allowlist `ENV_ALLOWLIST` (`PATH`, `HOME`, `LANG`, `LC_ALL`, `TZ`, `TMPDIR`).
- Nessun `--effort` sui modelli con suffisso (`gemini-helium-low`) e nessun `--server` in modalità `--print=`.
- Ogni slot caldo usa una `slot_dir` dedicata (`0700`) rimossa al rilascio.
- Nessun segreto in chiaro in Git o nei log; `api_key` salvata in `/data/config/api_key` con permessi `0600`.
- `PATH` runtime minimale senza directory `sbin`; `groupadd`/`useradd` invocati con path assoluti `/usr/sbin/...` solo durante il build Docker.
