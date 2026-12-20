# HA-Agy-Bridge Workspace Router

## Struttura
- `backend/src/ha_agy_bridge/`: runtime core (`config.py`, `agy_server.py`, `warm_pool.py`, `tool_adapter.py`, `auth.py`, `updater.py`).
- `tests/`: test suite pytest asyncio con fake eseguibile `agy` reale.

## Invarianti
- Ogni subprocess `agy` usa `build_agy_env()` (solo `PATH`, `HOME`, `LANG`, `LC_ALL`, `TZ`, `TMPDIR`), `start_new_session=True` e cleanup process group `SIGTERM -> SIGKILL`.
- Mai passare `--effort` su modelli con suffisso (`gemini-helium-low`). Validare sempre il nome modello con `validate_model()`.
- Ogni slot caldo usa una `slot_dir` dedicata (`0700`) rimossa al rilascio.
- Nessun segreto, IP LAN personale o path personale hardcoded.
- Aggiornamenti CLI sempre sotto `asyncio.Lock` con ordine `cancel_login -> DRAINING -> STOPPED -> server.stop -> backup atomico -> update -> verifica -> restart` e rollback su errore.

## Test mirati Fase 1
`uv run --with pytest --with pytest-asyncio --with pydantic --with httpx pytest tests/test_warm_pool.py tests/test_tool_adapter.py tests/test_updater.py -q --tb=short`
