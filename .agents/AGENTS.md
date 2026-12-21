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

## Versioning, Bump & Changelog
- Adottare **SemVer** (`MAJOR.MINOR.PATCH`: `PATCH` per bugfix, `MINOR` per nuove funzionalità, `MAJOR` per breaking changes).
- **Modifiche Add-on / Backend** (`backend/`, `ha_agy_bridge/`): aggiornare in modo sincrono la versione in `ha_agy_bridge/config.yaml`, `pyproject.toml` e `backend/src/ha_agy_bridge/__init__.py`, e aggiungere una voce chiara in `ha_agy_bridge/CHANGELOG.md` (necessario per il tag GHCR e il rilevamento dell'update su HAOS Supervisor).
- **Modifiche Custom Integration** (`custom_components/ha_agy_bridge/`): aggiornare `version` in `custom_components/ha_agy_bridge/manifest.json`, aggiornare `ha_agy_bridge/CHANGELOG.md` (o le note di rilascio) e creare una GitHub Release/tag `vX.Y.Z` quando si pubblica una release per HACS.
- **Rilascio Sincronizzato Add-on + Custom Integration (Obbligatorio)**: ogni aggiornamento dell'add-on deve verificare e preparare **anche** la custom integration (contratto API, feature flag, bump sincrono di `manifest.json` e tag/GitHub Release `vX.Y.Z` per HACS) per evitare rilasci a metà. Dopo ogni rilascio, ricordare sempre esplicitamente all'utente che su HAOS vanno aggiornati **entrambi**: Add-on (Supervisor) e Custom Integration (HACS + riavvio Home Assistant).
- **Modifiche solo docs / test / CI**: nessun bump di versione obbligatorio salvo rilascio di una nuova release.

## Allineamento Documentazione (Obbligatorio)
- Ad ogni aggiornamento di funzionalità, bugfix rilevante o prima di ogni `git push`, verificare e aggiornare **sempre** la documentazione affinché rifletta lo stato reale del repository:
  - `docs/roadmap.md` (spostare in *Completato* ciò che è rilasciato e aggiornare i *Prossimi Step*).
  - `README.md` e `README.it.md` (funzionalità, opzioni, entità HA, workflow CI/release).
  - `ha_agy_bridge/CHANGELOG.md` (voce per ogni nuova versione o modifica utente).
- Non considerare concluso un push o una release se `docs/` o i `README` restano disallineati rispetto al codice rilasciato.
