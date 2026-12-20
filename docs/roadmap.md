# Roadmap — HA-Agy-Bridge

## Completato
- [x] **MVP Core (`v0.1.0`–`v0.1.1`)**: Warm Pool 2 slot (`agy 1.6.1 stream-json`), API OpenAI-compatible `:8000`, Ingress UI (`:18099` HAOS / `:8099` standalone), mDNS/Zeroconf, Updater con rollback atomico, container Debian Bookworm non-root `agy:agy`, Custom Integration HA, icone/logo e documentazione bilingue.
- [x] **Add-on Store / GHCR Multi-Arch CI**: workflow GitHub Actions (`.github/workflows/build-addon.yml`) per test `pytest` + build/push automatico immagini `amd64`/`aarch64` su GHCR ad ogni push su `main`.
- [x] **AI Task (`GENERATE_DATA`)**: entità nativa `AgyBridgeAITaskEntity` per automazioni e suggerimenti AI in Home Assistant.
- [x] **LLM API & Assist Tool Calling (`v0.2.0`–`v0.2.2`)**: migrazione a `ChatLog` nativo con `ConversationEntityFeature.CONTROL` dinamico, selettore `llm_hass_api` (default `["assist"]`, svuotabile per modalità solo chat), hardening `tool_adapter.py`, dipendenza `voluptuous-openapi>=0.1.0` e sanitizzazione `_Unsupported`.
- [x] **Streaming SSE, AI Task Strutturato & Diagnostica (`v0.3.0`)**:
  - Streaming vocale SSE in tempo reale (`client.chat_completions_stream`, `_attr_supports_streaming = True`, `ChatLog.async_add_delta_content_stream`, teardown `contextlib.aclosing`).
  - Validazione schema `structure` in `ai_task.py` tramite `voluptuous_openapi.convert` + `sanitize_json_schema` centralizzata + fallback `JSONDecoder.raw_decode`.
  - Entità diagnostiche (`connected`, `authenticated`, `ready_slots`, `active_model`) basate su `GET /health` ogni 30s (`AgyBridgeHealthCoordinator`) e `diagnostics.py` nativo con redazione `api_key` (`async_redact_data`).
- [x] **Fix Deprecazione HA 2027.11 (`v0.3.1`)**: uso di `ToolResultContent.result` al posto di `ToolResultContent.tool_result` in `conversation.py` senza emettere warning.
- [x] **GitHub Release Automatica (HACS)**: workflow `.github/workflows/release.yml` che crea/aggiorna automaticamente la GitHub Release su push di tag `v*` estraendo le note da `ha_agy_bridge/CHANGELOG.md`.

## Prossimi Step (`v0.4.0` candidati)
- [ ] **Verifica live post-riavvio su HAOS**: smoke test completo delle 4 entità diagnostiche, export `diagnostics.json`, streaming vocale Assist (zero warning `tool_result`) e AI Task strutturato.
- [ ] **Allegati immagine / Vision**: supporto immagini in `ai_task.py` e `conversation.py` (es. analisi snapshot telecamere Home Assistant).
- [ ] **Metriche Warm Pool estese**: esporre warm hit rate, richieste servite, versione CLI `agy` installata e disponibilità aggiornamenti nei sensori diagnostici.
- [ ] **Opzioni avanzate modello**: timeout configurabile e supporto `effort` sui modelli che lo consentono.
