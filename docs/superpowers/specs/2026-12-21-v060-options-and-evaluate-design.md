# HA-Agy-Bridge v0.6.0 — Opzioni Avanzate Modello (`timeout`, `effort`) e `ai_task.evaluate`

**Data:** 2026-12-21  
**Stato:** Bozza per revisione utente (Spec Review Gate)  
**Target Release:** `v0.6.0` (rilascio sincronizzato Add-on + Custom Integration)  
**Base di riferimento:** `main @ 294d64c` (`v0.5.0`), Home Assistant Core `2026.12.3`

---

## 1. Contesto e Obiettivi

Con `v0.4.0` (vision/allegati) e `v0.5.0` (metriche estese Warm Pool & CLI in `/health` e diagnostiche HA), il bridge copre conversazione, tool calling, `ai_task.generate_data` con allegati e osservabilità.

Per `v0.6.0` la roadmap prevede due evoluzioni coese:
1. **Parte 1 — Opzioni avanzate modello (`timeout` e `effort`)**: permettere all'utente di configurare direttamente dalla UI di Home Assistant il timeout per richiesta e il livello opzionale di `effort` (`--effort` di `agy` CLI), mantenendo la gestione Zero Friction sui modelli che codificano già l'effort nel nome.
2. **Parte 2 — Supporto nativo `ai_task.evaluate`**: implementare `AITaskEntityFeature.EVALUATE` e `_async_evaluate` per valutare domande strutturate (`noul`, `choice`, `score`) su `state`, `attachments` o entrambi in un'unica chiamata batch.

### Obiettivi espliciti
- Configurazione unica da UI HA per `request_timeout` (`10..300` s, default `60`) propagata per singola richiesta al backend con cap di sicurezza server-side (`max_request_timeout_s`, default `300.0`).
- Supporto opzionale `reasoning_effort` (`none`, `low`, `medium`, `high`, `xhigh`, `max`) su `/v1/chat/completions`, applicato esclusivamente ai modelli senza suffisso effort.
- Implementazione completa di `ai_task.evaluate` aderente alle dataclass di Home Assistant Core `2026.12.3` (`NoulAnswer`, `ChoiceAnswer`, `ScoreAnswer`, `EvaluationTaskResult`).
- Retrocompatibilità totale con i client OpenAI-compatibili esistenti e con i test esistenti (Regression Test Freeze).

### Non-obiettivi
- Nessun nuovo endpoint HTTP dedicato (`/v1/evaluate` escluso per YAGNI: `agy` CLI non espone logprobs nativi e risponde via JSON strutturato su `/v1/chat/completions`).
- Nessuna riscrittura automatica del suffisso del nome modello (es. `gemini-helium-low` non viene trasformato in `gemini-helium-high`).
- Nessuna modifica al protocollo allegati (`attachments.py` viene riusato così com'è).

---

## 2. Approccio Architetturale e Decisioni di Design

L'architettura estende in modo incrementale i contratti già esistenti:

1. **`effort` (Zero Friction)**: se l'utente imposta un valore di `effort` in Home Assistant e seleziona un modello con suffisso effort nel nome (es. `gemini-helium-low`, `gemini-4-neon-medium`), il backend **ignora silenziosamente** `--effort` (emettendo un log `DEBUG`) e applica `--effort` solo ai modelli senza suffisso (es. `gemini-pro-orchestrator`, `gemini-pro-orchestrator-neon`).
2. **`timeout` (Single Source of Truth + Cap server-side)**: il valore `request_timeout` configurato in UI HA (`10..300` s, default `60`) è propagato per richiesta al backend nel body JSON. `AgyBridgeClient` usa `httpx` timeout `request_timeout + 5.0` s come margine di trasporto. Il backend applica comunque `max_request_timeout_s` (`300.0` s default) come tetto di sicurezza.
3. **`ai_task.evaluate` (Single-Shot Batch + Normalizzazione sicura)**: tutte le domande di `EvaluationTask.questions` vengono inviate in una singola chiamata `client.chat_completions`. Le probabilità vengono validate sui vincoli strutturali (JSON valido, ID/chiavi esatte, valori numerici finiti e non negativi, somma `> 0`) e normalizzate in sicurezza (`clamp [0, 1]` per `noul`, normalizzazione a somma `1.0` per `choice` e `score`).

---

## 3. Parte 1 — `effort` e `timeout` (Backend + Integrazione HA)

### 3.1 Contratto API Backend (`/v1/chat/completions`)

In `backend/src/ha_agy_bridge/api_openai.py`, `ChatCompletionRequest` viene esteso con due campi opzionali retrocompatibili:

- `reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None`
- `timeout: float | None = Field(default=None, gt=0)`

Entrambi i campi sono opzionali; richieste che li omettono continuano a comportarsi esattamente come in `v0.5.0`.

### 3.2 Configurazione Backend (`config.py` + `ha_agy_bridge/config.yaml`)

In `backend/src/ha_agy_bridge/config.py`:
- Aggiungere a `Settings`:
  - `max_request_timeout_s: float = Field(default=300.0, gt=0)`
- In `load_settings()`:
  - Mappare in `env_map`:
    - `"REQUEST_TIMEOUT_S": ("request_timeout_s", float)`
    - `"MAX_REQUEST_TIMEOUT_S": ("max_request_timeout_s", float)`
  - Leggere `max_request_timeout_s` dalle opzioni JSON (`default=300.0`).
- In `ha_agy_bridge/config.yaml`:
  - Esporre opzionalmente `request_timeout_s` e `max_request_timeout_s` nello schema dell'add-on con default coerenti (`60` e `300`) e limiti positivi.

Calcolo del timeout effettivo in `api_openai.py`:
```python
requested_timeout = req.timeout if req.timeout is not None else settings.request_timeout_s
effective_timeout = min(requested_timeout, settings.max_request_timeout_s)
```
Questo valore viene passato a `warm_pool.acquire_and_run(..., timeout=effective_timeout, effort=effective_effort)`.

### 3.3 Invariante `effort` e Gestione `WarmPool`

In `backend/src/ha_agy_bridge/config.py` (o helper puro in `warm_pool.py` esportato da `config.py`):

```python
EFFORT_LEVELS = ("none", "low", "medium", "high", "xhigh", "max")
_EFFORT_SUFFIX_RE = re.compile(r"-(?:none|low|medium|high|xhigh|max)$", re.IGNORECASE)

def resolve_effective_effort(model: str, effort: str | None) -> str | None:
    if effort is None:
        return None
    cleaned = effort.strip().lower()
    if not cleaned:
        return None
    if cleaned not in EFFORT_LEVELS:
        raise ValueError(f"Invalid effort level: {effort!r}")
    if _EFFORT_SUFFIX_RE.search(model):
        logger.debug("Ignoring effort=%s for suffixed model=%s", cleaned, model)
        return None
    return cleaned
```

In `backend/src/ha_agy_bridge/warm_pool.py`:
- `_Slot` memorizza sia `model: str` sia `effort: str | None = None`.
- Il pool caldo continua a pre-allocare slot per `(self._settings.default_model, None)`.
- `acquire_and_run` accetta `effort: str | None = None`:
  - Calcola `effective_effort = resolve_effective_effort(validated_model, effort)`.
  - Riusa uno slot dal pool caldo **solo** se `validated_model == slot.model and effective_effort == slot.effort` (cioè per il caso normale `validated_model == self._settings.default_model and effective_effort is None`).
  - In caso di mismatch di modello o `effort`, esegue lo spawn on-demand passando `["--effort", effective_effort]` ad `agy` CLI **solo quando `effective_effort is not None`**.
- **Invariante garantita**: un subprocess `agy` avviato per un modello con suffisso (`gemini-helium-low`, `claude-sonnet-5-5-high`, ecc.) non riceverà mai il flag `--effort`.

### 3.4 UI, Opzioni e Client Home Assistant

In `custom_components/ha_agy_bridge/const.py`:
- `CONF_REQUEST_TIMEOUT = "request_timeout"`
- `CONF_EFFORT = "effort"`
- `DEFAULT_REQUEST_TIMEOUT = 60`
- `MIN_REQUEST_TIMEOUT = 10`
- `MAX_REQUEST_TIMEOUT = 300`
- `DEFAULT_EFFORT = ""` (stringa vuota = Default/Auto, nessun campo inviato)
- `EFFORT_OPTIONS = ("none", "low", "medium", "high", "xhigh", "max")`

In `custom_components/ha_agy_bridge/config_flow.py`:
- In `AgyBridgeConfigFlow._async_handle_credentials_step`: inizializzare nelle opzioni anche `CONF_REQUEST_TIMEOUT: DEFAULT_REQUEST_TIMEOUT` e `CONF_EFFORT: DEFAULT_EFFORT`.
- In `AgyBridgeOptionsFlow.async_step_init`:
  - Campo `CONF_REQUEST_TIMEOUT`: `NumberSelector` (`min=10`, `max=300`, `step=1`, `mode=box`), intero validato in `[10, 300]`.
  - Campo `CONF_EFFORT`: `SelectSelector` dropdown con opzione vuota `""` (etichetta Default/Auto) più i 6 valori `EFFORT_OPTIONS`.
  - Persistenza normalizzata in `entry.options`.
- Aggiornare `custom_components/ha_agy_bridge/strings.json` e `translations/*.json` con etichette/descrizioni per `request_timeout` ed `effort`.

In `custom_components/ha_agy_bridge/client.py`:
- `chat_completions(..., timeout: float | None = None, reasoning_effort: str | None = None)`
- `chat_completions_stream(..., timeout: float | None = None, reasoning_effort: str | None = None)`
- Includere nel body JSON `"timeout"` solo se `timeout is not None` e `"reasoning_effort"` solo se `reasoning_effort` è una stringa non vuota.
- Se `timeout is not None`, usare per la chiamata HTTP un timeout per-richiesta `max(float(timeout) + 5.0, self._default_timeout)` oppure l'istanza client inizializzata con `timeout = float(request_timeout) + 5.0` (margine di trasporto +5s affinché il backend possa restituire errori puliti prima del timeout lato `httpx`).

In `custom_components/ha_agy_bridge/__init__.py`:
- Leggere `request_timeout = _parse_request_timeout(entry.options.get(CONF_REQUEST_TIMEOUT))` (clamp `[10, 300]`, fallback `60`).
- Istanziare `AgyBridgeClient(base_url=base_url, api_key=..., timeout=float(request_timeout) + 5.0)`.
- Il listener `_async_update_listener` già esistente ricarica automaticamente l'entry al salvataggio delle opzioni.

In `custom_components/ha_agy_bridge/conversation.py` e `custom_components/ha_agy_bridge/ai_task.py`:
- Leggere `request_timeout` e `effort` (`None` se `""`) da `self._entry.options`.
- Passare `timeout=request_timeout` e `reasoning_effort=effort` a `client.chat_completions_stream` e `client.chat_completions`.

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

1. **Preparazione allegati**: se `task.attachments` è presente, preparare i contenuti utente tramite `async_prepare_chat_log_user_contents` in `attachments.py`. In caso di `AttachmentError`, sollevare `HomeAssistantError`.
2. **Validazione input**: se `task.questions` è vuoto, sollevare `HomeAssistantError`. Se sia `task.state is None` sia non ci sono allegati preparati, sollevare `HomeAssistantError`.
3. **Costruzione prompt batch**:
   - Un helper puro (in `custom_components/ha_agy_bridge/ai_task.py` o `evaluate.py` importato da `ai_task.py`, testabile senza Home Assistant installato) costruisce:
     - `system`: istruzioni rigide di restituzione **solo JSON valido** senza fence markdown, con schema esatto keyed by `question_id`:
       - per `noul`: `{"noul": <float in [0, 1]>}`
       - per `choice`: `{"probabilities": {<criterion_key>: <float >= 0>, ...}}`
       - per `score`: `{"probabilities": [<float >= 0>, ...]}` (stessa lunghezza di `criteria`)
     - `user`: JSON compatto di `task.state` (se non `None`), elenco ordinato delle domande con `id`, `type`, `instructions` e `criteria`, più eventuali parti `image_url` degli allegati.
4. **Chiamata bridge**: invocare `client.chat_completions(model=model, messages=messages, timeout=request_timeout, reasoning_effort=effort)`. Mappare `AgyAuthError`, `AgyRateLimitError`, `AgyUnavailableError`, `AgyBridgeError` in `HomeAssistantError` coerenti con `_async_generate_data`.
5. **Parsing e normalizzazione sicura**:
   - Estrarre il testo con `extract_reply_text(payload)` e parsare il JSON riusando la logica di stripping fence / `raw_decode` già presente in `parse_structured_json`.
   - Verificare che l'oggetto radice contenga tutte le chiavi di `task.questions` (chiavi mancanti o tipo non `dict` -> `ValueError` -> `HomeAssistantError`).
   - Per ogni domanda:
     - **`noul`**: leggere `raw_val = item["noul"]`; deve essere `int | float` (escludere `bool`) e finito (`math.isfinite`). Applicare `clamp(float(raw_val), 0.0, 1.0)`.
     - **`choice`**: leggere `probs_raw = item["probabilities"]`; deve essere `dict` con l'esatto insieme di chiavi di `question.criteria` (tutte numeriche finite, non `bool`, `>= 0`). Calcolare `total = sum(probs.values())`; se `total <= 0`, sollevare `ValueError`. Normalizzare `p / total`, scegliere `choice = max(criteria_keys, key=lambda k: (normalized[k], -idx))` (tie-break deterministico).
     - **`score`**: leggere `probs_raw = item["probabilities"]`; deve essere `list` con `len == len(question.criteria)` (tutti numerici finiti, non `bool`, `>= 0`). Calcolare `total = sum(probs)`; se `total <= 0`, sollevare `ValueError`. Normalizzare `[p / total for p in probs]` e calcolare il valore atteso `score = sum(i * p for i, p in enumerate(normalized))`.
6. **Restituzione**: costruire `NoulAnswer` / `ChoiceAnswer` / `ScoreAnswer` e ritornare `EvaluationTaskResult(answers=answers)`.

### 4.4 Matrice Errori

| Condizione | Comportamento |
|---|---|
| Allegato non valido / non leggibile | `HomeAssistantError("Invalid attachment: ...")` prima della chiamata HTTP |
| `task.questions` vuoto o privo di `state` e `attachments` | `HomeAssistantError` esplicito |
| Risposta vuota / JSON malformato / ID domanda mancante | `HomeAssistantError("Antigravity Bridge returned invalid evaluation JSON...")` |
| Chiavi `choice` errate, lunghezza `score` errata, `NaN`/`inf`, negativi o somma `<= 0` | `HomeAssistantError` esplicito |
| Auth / rate limit / timeout / bridge offline | `HomeAssistantError` con stesso mapping di `_async_generate_data` |

---

## 5. Strategia di Testing (TDD Falsificabile & Regression Freeze)

- **Regression Test Freeze**: nessun test esistente in `tests/` viene modificato per adattarlo.
- **Backend (`tests/test_config.py`, `tests/test_warm_pool.py`, `tests/test_api_openai.py`)**:
  - `resolve_effective_effort`: casi `None`, `""`, modello senza suffisso (`gemini-pro-orchestrator` -> `"high"`), modello con suffisso (`gemini-helium-low`, `claude-sonnet-5-5-high` -> `None`), valore invalido (`ValueError`).
  - `WarmPool`: fake `agy` registra `argv` ricevuto; verifica presenza di `["--effort", "high"]` per modello senza suffisso e assenza totale di `--effort` per modello con suffisso; verifica che un mismatch su `effort` non riusi lo slot caldo `(default_model, None)`.
  - `api_openai`: verifica propagazione `reasoning_effort` e `timeout` fino a `acquire_and_run`, clamp server-side a `max_request_timeout_s`, e retrocompatibilità quando omessi.
- **HA Integration (`tests/test_ha_integration.py`)**:
  - `OptionsFlow` e `ConfigFlow`: salvataggio e validazione di `request_timeout` (`10..300`, clamp/default `60`) ed `effort` (`""` e valori validi).
  - `AgyBridgeClient`: verifica timeout `httpx = request_timeout + 5.0`, inclusione condizionale di `timeout` e `reasoning_effort` nel JSON solo quando valorizzati.
  - `ai_task.evaluate`: helper puri per costruzione prompt batch e parsing/normalizzazione (`noul`, `choice`, `score`), tie-break deterministico, `state` + `attachments`, e tutti i casi di errore falsificabili (`bool` rifiutato, `NaN`, negativi, somma `0`, chiavi errate, lunghezza errata, ID mancante, JSON invalido).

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
  - `docs/roadmap.md` (spostare in *Completato* le due voci di `v0.6.0`)
  - `README.md` e `README.it.md` (opzioni `request_timeout`/`effort` e supporto `ai_task.evaluate`)
- Tag e GitHub Release `v0.6.0` per HACS (dopo OK utente al push).
- Promemoria finale all'utente: aggiornare **entrambi** su HAOS — Add-on (Supervisor) e Custom Integration (HACS + riavvio Home Assistant).
