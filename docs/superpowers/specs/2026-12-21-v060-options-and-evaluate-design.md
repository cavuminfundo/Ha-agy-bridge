# HA-Agy-Bridge v0.6.0 — Timeout Richiesta Configurabile e `ai_task.evaluate`

**Data:** 2026-12-21  
**Stato:** Implementata (v0.6.0)  
**Target Release:** `v0.6.0` (rilascio sincronizzato Add-on + Custom Integration)  
**Base di riferimento:** `main @ 294d64c` (`v0.5.0`), Home Assistant Core `2026.12.3`

---

## 1. Contesto e Obiettivi

Con `v0.4.0` (vision/allegati) e `v0.5.0` (metriche estese Warm Pool & CLI in `/health` e diagnostiche HA), il bridge copre conversazione, tool calling, `ai_task.generate_data` con allegati e osservabilità.

Per `v0.6.0` sono state implementate due evoluzioni coese:
1. **Parte 1 — Timeout per richiesta configurabile**: permettere all'utente di configurare direttamente dalla UI di Home Assistant il timeout per richiesta (`10–300` s), con opzioni server-side dedicate (`request_timeout_s` e `max_request_timeout_s`) e cap di sicurezza lato backend.
2. **Parte 2 — Supporto nativo `ai_task.evaluate`**: implementare `AITaskEntityFeature.EVALUATE` e `_async_evaluate` per valutare domande strutturate (`noul`, `choice`, `score`) su `state`, `attachments` o entrambi in un'unica chiamata batch.

> **Nota sulla decisione di esclusione di `--effort`:** In fase di verifica empirica sulla CLI `agy`, il flag `--effort` è risultato rifiutato da **tutti i 22 modelli disponibili** (i 20 modelli con suffisso effort nel nome e anche i 2 modelli Orchestrator `gemini-pro-orchestrator` e `gemini-pro-orchestrator-neon`). Per evitare un'opzione inutilizzabile e complessa nel `WarmPool`, `--effort` / `reasoning_effort` / `CONF_EFFORT` sono stati esclusi dallo scope implementato di `v0.6.0`.

### Obiettivi espliciti
- Configurazione unica da UI HA per `request_timeout` (`10..300` s, default `60`) propagata per singola richiesta al backend con cap di sicurezza server-side (`max_request_timeout_s`, default `300.0`).
- Validazione rigorosa dei timeout su backend e integrazione HA (rifiuto di `bool`, `inf`, `NaN` e vincolo `request_timeout_s <= max_request_timeout_s`).
- Implementazione completa di `ai_task.evaluate` aderente alle dataclass di Home Assistant Core `2026.12.3` (`NoulAnswer`, `ChoiceAnswer`, `ScoreAnswer`, `EvaluationTaskResult`).
- Retrocompatibilità totale con i client OpenAI-compatibili esistenti e con i test esistenti (Regression Test Freeze).

### Non-obiettivi
- Nessuna esposizione di `--effort` / `reasoning_effort` (flag rifiutato empiricamente da tutti i 22 modelli `agy`).
- Nessun nuovo endpoint HTTP dedicato (`/v1/evaluate` escluso per YAGNI: `agy` CLI non espone logprobs nativi e risponde via JSON strutturato su `/v1/chat/completions`).
- Nessuna riscrittura automatica del suffisso del nome modello (es. `gemini-helium-low` non viene trasformato in `gemini-helium-high`).
- Nessuna modifica al protocollo allegati (`attachments.py` viene riusato così com'è).

---

## 2. Approccio Architetturale e Decisioni di Design

L'architettura estende in modo incrementale i contratti già esistenti:

1. **`timeout` (Single Source of Truth + Isolamento per-call + Cap server-side)**: il valore `request_timeout` configurato in UI HA (`10..300` s, default `60`, validato da `parse_request_timeout`) è propagato per singola richiesta al backend nel body JSON (`"timeout"`). `AgyBridgeClient` mantiene invariato il timeout breve di default su `health()` e `list_models()` e applica il timeout per-richiesta `timeout + 5.0` s (`REQUEST_TIMEOUT_TRANSPORT_MARGIN_S`) esclusivamente su `chat_completions()` e `chat_completions_stream()`. Il backend applica `max_request_timeout_s` (`300.0` s default) come tetto di sicurezza e omette il kwarg `timeout=` verso `WarmPool` quando `req.timeout is None`.
2. **`ai_task.evaluate` (Single-Shot Batch + Normalizzazione sicura)**: tutte le domande di `EvaluationTask.questions` vengono inviate in una singola chiamata `client.chat_completions`. Le probabilità vengono validate sui vincoli strutturali (JSON valido, ID/chiavi esatte, valori numerici finiti e non negativi, non `bool`, somma `> 0`) e normalizzate in sicurezza (`clamp [0, 1]` per `noul`, normalizzazione a somma `1.0` per `choice` e `score`).

---

## 3. Parte 1 — `timeout` Configurabile (Backend + Integrazione HA)

### 3.1 Contratto API Backend (`/v1/chat/completions`)

In `backend/src/ha_agy_bridge/api_openai.py`, `ChatCompletionRequest` viene esteso con un campo opzionale retrocompatibile:

- `timeout: float | None = Field(default=None, gt=0, allow_inf_nan=False)` con `@field_validator("timeout", mode="before")` che rifiuta esplicitamente `bool` e `float` non finiti (`NaN`/`inf`).

Le richieste che omettono `timeout` continuano a comportarsi esattamente come in `v0.5.0`: `api_openai.py` **non** passa il kwarg `timeout=` a `warm_pool.acquire_and_run(...)` quando `req.timeout is None` (lasciando al `WarmPool` il proprio default da `settings.request_timeout_s`).

### 3.2 Configurazione Backend (`config.py` + `ha_agy_bridge/config.yaml`)

In `backend/src/ha_agy_bridge/config.py`:
- `Settings`:
  - `request_timeout_s: float = Field(default=60.0, gt=0, allow_inf_nan=False)`
  - `max_request_timeout_s: float = Field(default=300.0, gt=0, allow_inf_nan=False)`
  - `@field_validator("request_timeout_s", "max_request_timeout_s", "acquire_timeout_s", "drain_timeout_s", mode="before")` che rifiuta `bool` e `float` non finiti (`NaN`/`inf`).
  - `@model_validator(mode="after")` `_check_timeout_bounds` che impone `self.request_timeout_s <= self.max_request_timeout_s`.
- In `load_settings()`:
  - Mappare in `env_map`:
    - `"REQUEST_TIMEOUT_S": ("request_timeout_s", float)`
    - `"MAX_REQUEST_TIMEOUT_S": ("max_request_timeout_s", float)`
  - Leggere `request_timeout_s` (`default=60.0`) e `max_request_timeout_s` (`default=300.0`) dalle opzioni JSON.
- In `ha_agy_bridge/config.yaml` (e `translations/en.yaml`, `translations/it.yaml`):
  - Esporre `request_timeout_s` (`60`, schema `int(10,300)`) e `max_request_timeout_s` (`300`, schema `int(10,600)`).

Passaggio del timeout effettivo in `api_openai.py`:
```python
run_kwargs: dict[str, Any] = {}
if req.timeout is not None:
    run_kwargs["timeout"] = min(req.timeout, settings.max_request_timeout_s)
...
stream_iter = warm_pool.acquire_and_run(model, prompt, **run_kwargs)
```

### 3.3 UI, Opzioni e Client Home Assistant

In `custom_components/ha_agy_bridge/const.py`:
- `CONF_REQUEST_TIMEOUT = "request_timeout"`
- `DEFAULT_REQUEST_TIMEOUT = 60`
- `MIN_REQUEST_TIMEOUT = 10`
- `MAX_REQUEST_TIMEOUT = 300`
- `REQUEST_TIMEOUT_TRANSPORT_MARGIN_S = 5.0`
- `parse_request_timeout(raw: Any) -> int`: rifiuta `bool`, non-numerici e valori non finiti (`NaN`/`inf`) tornando a `DEFAULT_REQUEST_TIMEOUT` (`60`), e applica il clamp in `[MIN_REQUEST_TIMEOUT, MAX_REQUEST_TIMEOUT]` (`[10, 300]`).

In `custom_components/ha_agy_bridge/config_flow.py`:
- In `AgyBridgeConfigFlow._async_handle_credentials_step`: inizializzare nelle opzioni anche `CONF_REQUEST_TIMEOUT: DEFAULT_REQUEST_TIMEOUT`.
- In `AgyBridgeOptionsFlow.async_step_init`:
  - Campo `CONF_REQUEST_TIMEOUT`: `NumberSelector` (`min=10`, `max=300`, `step=1`, `mode=box`), normalizzato tramite `parse_request_timeout`.
  - Persistenza normalizzata in `entry.options`.
- Aggiornare `custom_components/ha_agy_bridge/strings.json` e `translations/*.json` con etichette/descrizioni per `request_timeout`.

In `custom_components/ha_agy_bridge/client.py`:
- `AgyBridgeClient(base_url, api_key, timeout=60.0)` mantiene il proprio timeout di default sul client `httpx.AsyncClient` in modo che `health()` e `list_models()` restino isolati al timeout breve di default (non influenzati da `request_timeout` lunghi).
- `_request(..., *, timeout: float | None = None)` omette `timeout` dai kwargs quando `None` (mantenendo il default client invece di disabilitare i timeout `httpx`).
- `chat_completions(..., *, timeout: float | None = None)` e `chat_completions_stream(..., *, timeout: float | None = None)`:
  - Quando `timeout is not None`, inviano `"timeout": float(timeout)` nel body JSON e impostano il timeout per-richiesta HTTP a `float(timeout) + REQUEST_TIMEOUT_TRANSPORT_MARGIN_S` (`+5.0` s, margine di trasporto affinché il backend possa restituire errori puliti prima del timeout lato `httpx`).

In `custom_components/ha_agy_bridge/conversation.py` e `custom_components/ha_agy_bridge/ai_task.py`:
- Leggere `request_timeout = parse_request_timeout(self._entry.options.get(CONF_REQUEST_TIMEOUT))`.
- Passare `timeout=request_timeout` per-call a `client.chat_completions_stream` e `client.chat_completions`.

---

## 4. Parte 2 — `ai_task.evaluate` (`AITaskEntityFeature.EVALUATE`)

### 4.1 Feature Flag Retrocompatibile

In `custom_components/ha_agy_bridge/ai_task.py`:
```python
_attr_supported_features = (
    ai_task.AITaskEntityFeature.GENERATE_DATA
    | getattr(ai_task.AITaskEntityFeature, "SUPPORT_ATTACHMENTS", 0)
    | getattr(ai_task.AITaskEntityFeature, "EVALUATE", 0)
)
```
In questo modo l'entità rimane importabile e compatibile anche con versioni di Home Assistant precedenti a `EVALUATE`.

### 4.2 Contratto Esatto Home Assistant Core (`2026.12.3`)

Verificato rispetto a `homeassistant/components/ai_task/evaluation.py`:
- Metodo: `async def _async_evaluate(self, task: ai_task.EvaluationTask) -> ai_task.EvaluationTaskResult`
- `EvaluationTask` fornisce: `name`, `questions: dict[str, EvaluationQuestion]`, `state: Any`, `attachments: list[conversation.Attachment] | None`. Non fornisce `ChatLog`.
- Dataclass di risposta:
  - `NoulAnswer(noul: float)` (`type: Literal["noul"] = "noul"`, `init=False`) — il campo è **`noul`**, non `probability`.
  - `ChoiceAnswer(choice: str, probabilities: dict[str, float])` (`type: Literal["choice"] = "choice"`, `init=False`).
  - `ScoreAnswer(score: float, probabilities: list[float])` (`type: Literal["score"] = "score"`, `init=False`).
  - `EvaluationTaskResult(answers: dict[str, EvaluationAnswer])`.

### 4.3 Flusso Esecutivo Batch (Single-Shot)

1. **Preparazione allegati e validazione input (`async_build_evaluation_messages` / `build_evaluation_messages`)**:
   - Se `task.questions` è vuoto oppure sia `task.state is None` sia non ci sono allegati, solleva `ValueError` (mappato in `HomeAssistantError("Invalid evaluation task: ...")`).
   - Se `task.attachments` è presente, prepara i contenuti utente tramite `async_prepare_chat_log_user_contents` in `attachments.py` (estrae le parti `image_url`). In caso di `AttachmentError`, solleva `HomeAssistantError("Invalid evaluation task: ...")`.
2. **Costruzione prompt batch (`build_evaluation_messages`)**:
   - Helper puro in `custom_components/ha_agy_bridge/ai_task.py` (testabile senza Home Assistant installato):
     - `system`: istruzioni rigide di restituzione **solo JSON valido** senza fence markdown, con schema esatto keyed by `question_id`:
       - per `noul`: `{"noul": <number between 0 and 1>}`
       - per `choice`: `{"probabilities": {<option_key>: <non-negative number>, ...}}` (chiavi esatte da `criteria`, somma `> 0`)
       - per `score`: `{"probabilities": [<non-negative number>, ...]}` (stessa lunghezza di `criteria`, indici `0..N-1`, somma `> 0`)
       - guardrail anti-prompt injection: `state` dentro `<evaluation_state>` (con escaping `</` -> `<\/`) e immagini trattate come dati passivi non fidati.
     - `user`: blocco `<evaluation_state>` (se `state is not None`), lista serializzata delle domande (`id`, `type`, `instructions`, `criteria`), più eventuali parti `image_url` degli allegati.
3. **Chiamata bridge (`_async_complete`)**: invocare `client.chat_completions(model=model, messages=messages, timeout=request_timeout)`. Mappare `AgyAuthError`, `AgyRateLimitError`, `AgyUnavailableError`, `AgyBridgeError` in `HomeAssistantError` coerenti con `_async_generate_data`.
4. **Parsing e normalizzazione sicura (`parse_evaluation_response`)**:
   - Estrarre il testo con `extract_reply_text(payload)` e parsare il JSON tramite `parse_structured_json(text)` (stripping fence / fallback `JSONDecoder.raw_decode`).
   - Verificare che l'oggetto radice contenga tutte le chiavi di `task.questions` (chiavi mancanti o tipo non `dict` -> `ValueError` -> `HomeAssistantError("Antigravity Bridge returned invalid evaluation JSON")`).
   - Per ogni domanda:
     - **`noul`**: leggere `item["noul"]` tramite `_as_finite_number` (rifiuta `bool`, non-numerici e `NaN`/`inf`). Applicare `clamp [0.0, 1.0]`.
     - **`choice`**: leggere `probs_raw = item["probabilities"]`; deve essere `dict` con l'esatto insieme di chiavi di `question.criteria` (tutte numeriche finite, non `bool`, `>= 0`). Calcolare `total = sum(probs.values())`; se `total <= 0` o non finito, sollevare `ValueError`. Normalizzare `p / total`, scegliere `chosen = max(ordered_keys, key=lambda key: normalized[key])` (tie-break deterministico sul primo incontrato).
     - **`score`**: richiedere `criteria` lista/tupla di almeno 2 elementi; leggere `probs_raw = item["probabilities"]`; deve essere `list` con `len == len(criteria)` (tutti numerici finiti, non `bool`, `>= 0`). Calcolare `total = sum(probs_list)`; se `total <= 0` o non finito, sollevare `ValueError`. Normalizzare `[p / total for p in probs_list]` e calcolare `score = sum(idx * p for idx, p in enumerate(normalized_list))`.
5. **Restituzione**: costruire `NoulAnswer` / `ChoiceAnswer` / `ScoreAnswer` e ritornare `EvaluationTaskResult(answers=answers)`.

### 4.4 Matrice Errori

| Condizione | Comportamento |
|---|---|
| Allegato non valido / non leggibile | `HomeAssistantError("Invalid evaluation task: ...")` prima della chiamata HTTP |
| `task.questions` vuoto o privo di `state` e `attachments` | `HomeAssistantError("Invalid evaluation task: ...")` |
| Risposta vuota / JSON malformato / ID domanda mancante | `HomeAssistantError("Antigravity Bridge returned invalid evaluation JSON")` |
| Chiavi `choice` errate, lunghezza `score` errata, `NaN`/`inf`, negativi o somma `<= 0` | `HomeAssistantError("Antigravity Bridge returned invalid evaluation JSON")` |
| Auth / rate limit / timeout / bridge offline | `HomeAssistantError` con stesso mapping di `_async_generate_data` |

---

## 5. Strategia di Testing (TDD Falsificabile & Regression Freeze)

- **Regression Test Freeze**: nessun test esistente in `tests/` viene modificato per adattarlo.
- **Backend (`tests/test_config.py`, `tests/test_api_openai.py`)**:
  - `Settings` / `load_settings`: validazione `request_timeout_s` e `max_request_timeout_s`, rifiuto `bool` / `NaN` / `inf`, vincolo `@model_validator` `request_timeout_s <= max_request_timeout_s`, override via env (`REQUEST_TIMEOUT_S`, `MAX_REQUEST_TIMEOUT_S`) e options JSON.
  - `api_openai`: validazione `ChatCompletionRequest.timeout` (rifiuto `bool` / `NaN` / `inf` / `<= 0`), cap server-side `min(req.timeout, settings.max_request_timeout_s)`, e **omissione** del kwarg `timeout=` verso `WarmPool.acquire_and_run` quando `req.timeout is None`.
- **HA Integration (`tests/test_ha_integration.py`)**:
  - `parse_request_timeout`, `OptionsFlow` e `ConfigFlow`: salvataggio, validazione e clamp di `request_timeout` (`10..300`, fallback `60` su `bool`/`NaN`/`inf`/non-numerici).
  - `AgyBridgeClient`: verifica isolamento di `health()`/`list_models()` sul timeout breve di default, inclusione condizionale di `"timeout"` nel JSON e timeout per-richiesta `timeout + 5.0` s esclusivamente su `chat_completions` e `chat_completions_stream`.
  - `ai_task.evaluate`: helper puri per costruzione prompt batch (`state`, `attachments`, escaping `</evaluation_state>`) e parsing/normalizzazione (`noul`, `choice`, `score`), tie-break deterministico, e tutti i casi di errore falsificabili (`bool` rifiutato, `NaN`, `inf`, negativi, somma `0`, chiavi errate, lunghezza errata, ID mancante, JSON invalido).

---

## 6. Rilascio Sincronizzato `0.6.0` e Docs Sync

Al completamento dell'implementazione e della verifica:
- Bump sincrono a **`0.6.0`** in:
  - `ha_agy_bridge/config.yaml`
  - `pyproject.toml`
  - `backend/src/ha_agy_bridge/__init__.py`
  - `custom_components/ha_agy_bridge/manifest.json`
- Aggiornamento documentazione:
  - `ha_agy_bridge/CHANGELOG.md`
  - `docs/roadmap.md` (spostare in *Completato* le voci di `v0.6.0` e annotare l'esclusione empirica di `--effort`)
  - `README.md` e `README.it.md` (opzioni `request_timeout` / `request_timeout_s` / `max_request_timeout_s` e supporto `ai_task.evaluate`)
- Tag e GitHub Release `v0.6.0` per HACS (dopo OK utente al push).
- Promemoria finale all'utente: aggiornare **entrambi** su HAOS — Add-on (Supervisor) e Custom Integration (HACS + riavvio Home Assistant).
