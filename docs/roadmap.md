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
- [x] **Vision / Allegati immagine (`v0.4.0`)**: supporto allegati immagine (`JPEG`, `PNG`, `WebP`, `GIF`; max 4 immagini, 5 MiB/immagine, 12 MiB/richiesta) in `ai_task.py` (`AITaskEntityFeature.SUPPORT_ATTACHMENTS`, anche con `structure`) e `conversation.py` (`ConversationEntityFeature.SUPPORT_ATTACHMENTS`, cache di turno nel loop tool-calling, degradazione graceful su allegati storici, messaggi solo-immagine), modulo condiviso `attachments.py` (`O_NONBLOCK` + `S_ISREG` anti-TOCTOU/FIFO, MIME e magic bytes) e backend multimodale (`image_url` data URI base64 su ruoli `user`, `slot_dir/attachments/` `0o700`/`0o600` con `O_NOFOLLOW` e cleanup in `finally`, SSRF guard, guardrail anti-prompt injection `SEC-01`/`SEC-11`, ASGI HTTP `413` ~20 MiB, env var `AGY_MAX_ATTACHMENTS_PER_REQUEST`/`AGY_MAX_ATTACHMENT_BYTES`/`AGY_MAX_TOTAL_ATTACHMENT_BYTES`).
- [x] **Verifica live post-riavvio su HAOS (`v0.5.0`)**: smoke test completo su HAOS delle entità diagnostiche, export `diagnostics.json`, streaming vocale Assist (zero warning `tool_result`), AI Task strutturato e Vision con snapshot `camera.ingresso`.
- [x] **Metriche Warm Pool estese & Stato CLI (`v0.5.0`)**: metriche `warm_hits`, `on_demand_spawns`, `requests_served`, `warm_hit_rate` e stato CLI `agy` (`cli_version`, `cli_latest_version`, `cli_update_available`) esposti in `GET /health` via cache in memoria a zero-I/O con lifecycle sicuro in `UpdaterManager`, più 4 nuove entità diagnostiche HA (`warm_hit_rate`, `requests_served`, `cli_version`, `cli_update_available`) con traduzioni EN/IT.

## Prossimi Step (`v0.6.0` candidati)
- [ ] **Opzioni avanzate modello**: `timeout` configurabile e supporto `effort` sui modelli che lo consentono.
- [ ] **AI Task Evaluate (`ai_task.evaluate`)**: supporto alla valutazione AI Task nativa per automazioni e verifica qualità risposte in Home Assistant.
