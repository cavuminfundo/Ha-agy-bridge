# Changelog

## 0.6.1

- **`AgyServerManager` Diagnostics, Restart Hygiene & `DEGRADED` Auto-Recovery (`agy_server.py`)**:
  - Capture and log bounded `stderr` and exit codes from both `agy server status` (via `proc.communicate()`) and `agy server run` (via a continuous bounded `deque` drainer task preventing pipe deadlocks and unbounded memory growth).
  - Increase default `startup_timeout_s` (`10.0` -> `25.0` s) and `health_timeout_s` (`5.0` -> `8.0` s) to tolerate transient HAOS CPU/I/O spikes.
  - Guard against single transient `agy server status` failures while the managed daemon process is still alive via an immediate confirmation re-check before restarting.
  - Perform a clean best-effort `agy server stop` and `server_tmp` cleanup before relaunching during watchdog restarts (`clean_stop=True`), and terminate timed-out startup processes between retries.
  - Keep `_watchdog_loop` alive in `DEGRADED` state with periodic recovery attempts every `degraded_retry_interval_s` (`60.0` s default) instead of exiting permanently.
- **Italiano (Riepilogo `0.6.1`)**: Migliorati diagnostica, igiene dei riavvii e auto-recovery del watchdog di `AgyServerManager` (`agy_server.py`): cattura e log limitato di `stderr` ed exit code per `agy server status` (`communicate()`) e `agy server run` (task drainer asincrono con `deque` limitata anti-deadlock); aumentati `startup_timeout_s` (`10 -> 25` s) e `health_timeout_s` (`5 -> 8` s); doppio check immediato anti-falso positivo su singole cadute transitorie di `status` con processo ancora vivo; `agy server stop` best-effort + pulizia `server_tmp` prima di ogni riavvio del watchdog e cleanup dei processi in timeout; il watchdog non esce più in stato `DEGRADED`, ma ritenta automaticamente il ripristino ogni `60` s.

## 0.6.0

- **Configurable Per-Request Timeout (`config.py`, `api_openai.py`, `config.yaml`, `const.py`, `config_flow.py`, `client.py`, `conversation.py`, `ai_task.py`)**:
  - Add configurable `request_timeout` (`10–300` s, default `60`, validated via `parse_request_timeout`) in the Home Assistant integration options flow (with EN/IT translations) and propagate it per request in `/v1/chat/completions` (`"timeout"`).
  - Isolate `AgyBridgeClient` per-call timeouts: `health()` and `list_models()` keep the short default client timeout, while `chat_completions()` and `chat_completions_stream()` apply `timeout + 5.0` s (`REQUEST_TIMEOUT_TRANSPORT_MARGIN_S`) per request.
  - Add backend `request_timeout_s` (`10–300`, default `60`) and `max_request_timeout_s` (`10–600`, default `300`) options in `config.yaml` / `Settings` (with `REQUEST_TIMEOUT_S` / `MAX_REQUEST_TIMEOUT_S` env overrides, no-`bool`/no-`inf`/`NaN` validators, `request_timeout_s <= max_request_timeout_s` model validator, server-side clamping `min(req.timeout, settings.max_request_timeout_s)`, and omission of `timeout=` to `WarmPool` when `req.timeout is None`).
- **Native `ai_task.evaluate` Support (`ai_task.py`)**:
  - Enable `AITaskEntityFeature.EVALUATE` (backward-compatible `getattr` flag) and implement `_async_evaluate` for structured single-shot batch evaluation across `noul`, `choice`, and `score` questions using `state`, image `attachments`, or both.
  - Add pure helpers `build_evaluation_messages`, `async_build_evaluation_messages`, and `parse_evaluation_response` with `<evaluation_state>` prompt-injection escaping, strict numeric validation (rejecting `bool`, `NaN`, `inf`, negatives, and non-positive sums), deterministic `choice` tie-breaking, safe normalization, and `score` expected-value calculation.
- **Note on `--effort`**: Empirical testing across all 22 `agy` CLI models (20 effort-suffixed models plus `gemini-pro-orchestrator` and `gemini-pro-orchestrator-neon`) confirmed that `--effort` is rejected by every model, so `--effort` / `reasoning_effort` was intentionally excluded.
- **Italiano (Riepilogo `0.6.0`)**: Timeout per richiesta configurabile (`10–300` s, default `60`) nelle opzioni dell'integrazione HA (`request_timeout`, validato da `parse_request_timeout`, traduzioni EN/IT) propagato per singola chiamata a `/v1/chat/completions` con isolamento per-call in `AgyBridgeClient` (`health()`/`list_models()` restano al timeout breve di default; `chat_completions*` usano `timeout + 5.0` s per-richiesta) e opzioni add-on/backend `request_timeout_s` (`60`) e `max_request_timeout_s` (`300`) con validatori no-`bool`/no-`inf`/`NaN`, vincolo `request_timeout_s <= max_request_timeout_s`, clamp server-side e omissione del kwarg `timeout=` verso `WarmPool` quando omesso. Supporto nativo `ai_task.evaluate` (`AITaskEntityFeature.EVALUATE`, `_async_evaluate`) per valutazione batch di domande `noul`, `choice` e `score` su `state` e/o allegati immagine con validazione e normalizzazione sicura delle probabilità e escaping `<evaluation_state>`. Nota: `--effort` è stato escluso perché verificato empiricamente rifiutato da tutti i 22 modelli `agy` (inclusi `gemini-pro-orchestrator` e `gemini-pro-orchestrator-neon`).

## [0.5.0] (2026-12-21)

- **Extended Warm Pool Metrics & CLI Status in `GET /health` (`warm_pool.py`, `api_openai.py`, `main.py`)**: Expose `warm_hits`, `on_demand_spawns`, `requests_served`, and `warm_hit_rate` from the Warm Pool alongside `cli_version`, `cli_latest_version`, and `cli_update_available` via a zero-I/O in-memory cache (no subprocess invocations and no external HTTP calls per `/health` poll).
- **Safe Cache Lifecycle in `UpdaterManager` (`updater.py`)**: Populate the version cache on startup if missing after `on_start`, preserve cached values across transient HTTP errors, restore previous state on `perform_update()` rollback, and invalidate stale cache on `recover_from_backup_if_needed()`.
- **4 New Home Assistant Diagnostic Entities (`sensor.py`, `binary_sensor.py`, `strings.json`, `translations/en.json`, `translations/it.json`)**:
  - `sensor`: `warm_hit_rate` (`%`, `measurement`), `requests_served` (`total_increasing`), and `cli_version`.
  - `binary_sensor`: `cli_update_available` (`device_class: update`) exposing `installed_version` and `latest_version` extra state attributes, with full EN/IT translations.
- **Italiano (Riepilogo `0.5.0`)**: Metriche estese del Warm Pool (`warm_hits`, `on_demand_spawns`, `requests_served`, `warm_hit_rate`) e stato della CLI `agy` (`cli_version`, `cli_latest_version`, `cli_update_available`) esposti in `GET /health` tramite cache in memoria a zero-I/O (zero subprocess e zero chiamate HTTP esterne ad ogni poll); gestione sicura della cache in `UpdaterManager` (popolata allo startup se mancante dopo `on_start`, preservata su errori HTTP transitori, ripristinata in caso di rollback di `perform_update()` e invalidata in `recover_from_backup_if_needed()`); 4 nuove entità diagnostiche Home Assistant (`sensor`: `warm_hit_rate`, `requests_served`, `cli_version`; `binary_sensor`: `cli_update_available` con `device_class: update` e attributi `installed_version` / `latest_version`) con traduzioni complete EN/IT.

## [0.4.0] (2026-12-21)

- **Vision / Image Attachments in Home Assistant (`ai_task.py`, `conversation.py`)**: Enable `AITaskEntityFeature.SUPPORT_ATTACHMENTS` (including combined use with `structure` schemas) and `ConversationEntityFeature.SUPPORT_ATTACHMENTS`, with per-turn attachment caching across tool-calling loops, graceful degradation when historical attachments are no longer available on disk, and support for image-only user messages.
- **Shared Attachment Reader & Validation (`custom_components/ha_agy_bridge/attachments.py`)**: Add dedicated shared module performing non-blocking file reads off the event loop (`O_NONBLOCK` + `S_ISREG` anti-TOCTOU/FIFO checks) with MIME type and magic-bytes validation.
- **Multimodal Backend & Security Guardrails (`config.py`, `tool_adapter.py`, `warm_pool.py`, `api_openai.py`)**:
  - Support OpenAI `image_url` base64 data URIs (restricted to `user` role messages).
  - Materialize attachments into isolated `slot_dir/attachments/` directories (`0o700`/`0o600`, `O_NOFOLLOW`) cleaned up in `finally`.
  - Enforce SSRF guard (rejecting `http://`, `https://`, `file://`, and `image/svg+xml`), visual prompt-injection guardrails (`SEC-01`/`SEC-11`), and ASGI HTTP `413 Payload Too Large` guard (~20 MiB default).
  - Configure limits via environment variables `AGY_MAX_ATTACHMENTS_PER_REQUEST`, `AGY_MAX_ATTACHMENT_BYTES`, and `AGY_MAX_TOTAL_ATTACHMENT_BYTES`.
- **Supported Formats & Default Limits**: **JPEG** (`image/jpeg`/`image/jpg`), **PNG** (`image/png`), **WebP** (`image/webp`), and **GIF** (`image/gif`), defaulting to max **4 images** per request, **5 MiB** per image, and **12 MiB** total per request.
- **Italiano (Riepilogo `0.4.0`)**: Supporto **Vision / Allegati immagine** in `ai_task` (`AITaskEntityFeature.SUPPORT_ATTACHMENTS`, anche in combinazione con `structure`) e `conversation` (`ConversationEntityFeature.SUPPORT_ATTACHMENTS`, cache di turno nel loop tool-calling, degradazione graceful su allegati storici non più presenti e supporto messaggi solo-immagine); nuovo modulo condiviso `custom_components/ha_agy_bridge/attachments.py` con lettura sicura fuori dall'event loop (`O_NONBLOCK` + `S_ISREG` anti-TOCTOU/FIFO) e validazione MIME + magic bytes; backend multimodale (`config.py`, `tool_adapter.py`, `warm_pool.py`, `api_openai.py`) con data URI base64 `image_url` (solo ruoli `user`), materializzazione isolata in `slot_dir/attachments/` (`0o700`/`0o600`, `O_NOFOLLOW`) rimossa nel `finally`, SSRF guard (rifiuto `http://`/`https://`/`file://` e `image/svg+xml`), guardrail anti-prompt injection visiva (`SEC-01`/`SEC-11`), guardrail ASGI HTTP `413 Payload Too Large` (~20 MiB default) ed env var `AGY_MAX_ATTACHMENTS_PER_REQUEST`, `AGY_MAX_ATTACHMENT_BYTES`, `AGY_MAX_TOTAL_ATTACHMENT_BYTES`. Formati supportati: **JPEG** (`image/jpeg`/`image/jpg`), **PNG** (`image/png`), **WebP** (`image/webp`), **GIF** (`image/gif`); limiti default: max **4 immagini**, **5 MiB** per immagine, **12 MiB** totali per richiesta.

## 0.3.1

- **Custom Integration fix**: Prefer `ToolResultContent.result` over deprecated `ToolResultContent.tool_result` in `conversation.py` without accessing the deprecated property (silences HA warning and ensures compatibility with Home Assistant `2027.11.0`).
- **Italiano (`0.3.1`)**: Utilizzato `ToolResultContent.result` al posto della property deprecata `ToolResultContent.tool_result` in `conversation.py` senza accedervi quando `result` è presente (rimuove il warning nei log e garantisce compatibilità con Home Assistant `2027.11.0`).

## 0.3.0

- **Real-time SSE streaming (`conversation.py`, `client.py`)**: Add `AgyBridgeClient.chat_completions_stream()` and enable `_attr_supports_streaming = True` on `AgyBridgeConversationEntity` via native `ChatLog.async_add_delta_content_stream` with incremental text deltas, chunked `tool_calls` accumulation, `contextlib.aclosing` teardown, and atomic error handling.
- **Structured AI Task validation (`ai_task.py`)**: Reuse centralized `sanitize_json_schema()` from `client.py` with `voluptuous_openapi.convert(...)` for `structure` instructions, add `JSONDecoder.raw_decode` fallback extraction, and validate parsed JSON against callable `structure` schemas (wrapping validation errors as `HomeAssistantError`).
- **Diagnostics & Bridge status entities (`coordinator.py`, `binary_sensor.py`, `sensor.py`, `diagnostics.py`)**: Add `AgyBridgeClient.health()` polling every 30s via `AgyBridgeHealthCoordinator`, diagnostic entities (`connected`, `authenticated`, `ready_slots`, `active_model`) under the same service device, EN/IT translations, and native `diagnostics.py` with `api_key` redaction (`async_redact_data`).
- **Italiano (Riepilogo `0.3.0`)**: Streaming SSE in tempo reale in `client.py` e `conversation.py` (`_attr_supports_streaming = True`, `ChatLog.async_add_delta_content_stream` con teardown `aclosing` e gestione atomica errori); supporto AI Task `structure` con `voluptuous-openapi`, sanitizzazione centralizzata e validazione JSON; nuove entità diagnostiche (`connected`, `authenticated`, `ready_slots`, `active_model`) basate su `/health` con traduzioni EN/IT e `diagnostics.py` nativo con redazione `api_key`.

## 0.2.2

- **Custom Integration fix**: Sanitize `voluptuous_openapi.UNSUPPORTED` / `_Unsupported` sentinels and non-JSON-serializable objects produced by `voluptuous_openapi.convert(...)` in `conversation.py` before sending `tools` to `/v1/chat/completions` (fixes `TypeError: Object of type _Unsupported is not JSON serializable`).
- **Italiano (`0.2.2`)**: Sanitizzati i segnaposto `voluptuous_openapi.UNSUPPORTED` / `_Unsupported` e gli oggetti non serializzabili in JSON generati da `voluptuous_openapi.convert(...)` in `conversation.py` prima dell'invio dei `tools` a `/v1/chat/completions` (risolve `TypeError: Object of type _Unsupported is not JSON serializable`).

## 0.2.1

- **Custom Integration fix**: Declare `voluptuous-openapi>=0.1.0` in `custom_components/ha_agy_bridge/manifest.json` requirements so Home Assistant installs it automatically when loading `conversation.py` (fixes `ModuleNotFoundError: No module named 'voluptuous_openapi'`).
- **Italiano (`0.2.1`)**: Dichiarata la dipendenza `voluptuous-openapi>=0.1.0` in `custom_components/ha_agy_bridge/manifest.json` così Home Assistant la installa automaticamente al caricamento dell'integrazione (risolve `ModuleNotFoundError: No module named 'voluptuous_openapi'`).

## 0.2.0

- **Native Home Assistant LLM API & Assist control**: Add native LLM API support (Assist and other registered APIs such as MCP) in `conversation.py` via `ChatLog` (`_async_handle_message`, `async_provide_llm_data`, `async_add_assistant_content`), dynamic `ConversationEntityFeature.CONTROL`, and a `tool_calls` execution loop capped at 10 iterations.
- **Integration options (`llm_hass_api`)**: Add the `Control Home Assistant` / `Controllo di Home Assistant` multi-select option in the integration config/options flow (EN/IT translations) with defensive merging of temporarily offline APIs.
- **Tool adapter hardening**: Normalize empty, whitespace, or `None` `arguments` to `{}` and reject non-dict argument types in `tool_adapter.py`, preventing false confirmations on malformed `tool_calls`.
- **Backend version alignment**: Bind `FastAPI(..., version=__version__)` in `api_openai.py` to `ha_agy_bridge.__version__`.
- **Upgrade note (`0.1.x` -> `0.2.0`)**: Existing config entries missing the `llm_hass_api` key automatically default to `["assist"]` enabled so exposed entities can be controlled right away. This is reversible at any time by clearing the selector in the integration options (chat-only mode).
- **Italiano (Riepilogo `0.2.0`)**: Supporto nativo alle LLM API di Home Assistant (Assist e altre API registrate, es. MCP) in `conversation.py` tramite `ChatLog` con `ConversationEntityFeature.CONTROL` dinamico e loop `tool_calls` limitato a 10 iterazioni; nuovo selettore multiplo `Controllo di Home Assistant` (`llm_hass_api`) con merge difensivo delle API offline; hardening di `tool_adapter.py` su argomenti vuoti/non-dict e `tool_calls` malformati; allineamento `FastAPI(version=__version__)` in `api_openai.py`. **Nota di upgrade (`0.1.x` -> `0.2.0`)**: le entry esistenti prive della chiave `llm_hass_api` ereditano automaticamente `["assist"]` attivo di default (reversibile in qualsiasi momento svuotando il selettore nelle opzioni dell'integrazione per la modalità solo chat).

## 0.1.1

- Move HAOS Ingress port from `8099` to `18099` to prevent collisions with other `host_network` add-ons.
- Add sidebar panel title (`Antigravity Bridge`) and icon (`mdi:robot-outline`).
- Add transparent PNG add-on icon, logo, and bilingual documentation (`DOCS.md`).

## 0.1.0

- Initial release of HA-Agy-Bridge add-on and Home Assistant Custom Integration.
- OpenAI-compatible API (`/v1/models`, `/v1/chat/completions`, SSE streaming) backed by `agy` CLI 1.6.1+ with Warm Pool.
- Built-in Ingress Web UI with interactive Google OAuth login (`agy login --no-browser`), model selector, and atomic CLI updater with rollback.
- mDNS auto-discovery (`_ha-agy-bridge._tcp.local.`) and multi-arch (`amd64`, `aarch64`) GHCR images.
