<p align="center">
  <img src="ha_agy_bridge/logo.png" alt="Antigravity Bridge" width="140" />
</p>

<h1 align="center">HA-Agy-Bridge (Antigravity Bridge per Home Assistant)</h1>

<p align="center">
  <a href="README.md">🇬🇧 English</a> | <strong>🇮🇹 Italiano</strong>
</p>

<p align="center">
  Bridge locale OpenAI-compatible che collega <strong>Google Antigravity (<code>agy</code> CLI)</strong> a <strong>Home Assistant Assist</strong>, con Warm Pool a bassa latenza, dashboard Ingress integrata, auto-discovery mDNS e gestione automatica degli aggiornamenti CLI.
</p>

---

## Caratteristiche principali

- **Home Assistant Add-on + Custom Integration nello stesso repository**: immagine multi-arch (`amd64` / `aarch64`) pronta su GHCR + integrazione compatibile con **HACS**.
- **Warm Pool a bassa latenza**: mantiene slot `agy` pre-riscaldati e isolati per risposte rapide sui comandi vocali Assist.
- **Dashboard Web Ingress**: login Google OAuth interattivo (`agy login --no-browser`), visualizzazione stato Warm Pool, scelta modelli, copia API Key e aggiornamenti `agy` direttamente dentro Home Assistant.
- **Auto-Discovery mDNS (`_ha-agy-bridge._tcp.local.`)**: rilevamento automatico in *Impostazioni → Dispositivi e servizi* (senza trasmettere segreti in rete).
- **API OpenAI-compatible (`/v1/models`, `/v1/chat/completions`, `/health`)**: utilizzabile sia da Home Assistant Assist che da qualsiasi altro client compatibile OpenAI (streaming SSE e non-streaming).
- **LLM API Native & Streaming Vocale SSE**: controllo delle entità esposte via Assist (o altre LLM API registrate) tramite `ChatLog` nativo con delta in tempo reale (`_attr_supports_streaming = True`, loop tool calling fino a 10 iterazioni) e selettore configurabile `llm_hass_api`.
- **Vision & Allegati Immagine (`ai_task` + `conversation`)**: analisi di snapshot telecamere e immagini allegate dall'utente (`JPEG`, `PNG`, `WebP`, `GIF`) sia nelle conversazioni Assist che in `ai_task.generate_data` (anche in combinazione con schemi `structure`), con validazione data URI base64 e materializzazione isolata per slot.
- **AI Task Strutturato (`GENERATE_DATA` & `EVALUATE`)**: entità nativa `AgyBridgeAITaskEntity` con supporto a schemi `structure` (`voluptuous-openapi` + validazione JSON sanitizzata), allegati immagine e valutazione nativa `ai_task.evaluate` (domande `noul`, `choice` e `score` su `state` e/o allegati).
- **Diagnostica & Sensori Stato Bridge**: 8 entità diagnostiche (`connected`, `authenticated`, `cli_update_available`, `ready_slots`, `active_model`, `warm_hit_rate`, `requests_served`, `cli_version`) basate su `/health` ogni 30s (cache in memoria a zero-I/O lato backend) ed esportazione diagnostica nativa con redazione automatica della `api_key`.
- **CI/CD & Release HACS Automatiche**: GitHub Actions compila e pubblica immagini multi-arch su GHCR ad ogni push su `main` e crea automaticamente le GitHub Release da `ha_agy_bridge/CHANGELOG.md` ad ogni tag `v*`.

```text
Home Assistant (Assist / Voice / AI Task)
  └── Custom Integration (ha_agy_bridge)
        ├── Auto-Discovery mDNS (_ha-agy-bridge._tcp.local.)
        ├── Conversation (streaming SSE + Vision + tool calling nativo ChatLog)
        ├── AI Task (GENERATE_DATA + EVALUATE [noul/choice/score] + Vision + validazione JSON strutturato)
        ├── Entità Diagnostiche (connected, authenticated, cli_update_available, ready_slots, active_model, warm_hit_rate, requests_served, cli_version)
        └── Client OpenAI-compatible (POST /v1/chat/completions, GET /v1/models, GET /health)
              │
              ▼
Add-on HA-Agy-Bridge (HAOS o Docker Compose)
  ├── OpenAI API Server (:8000, Bearer token)
  ├── Dashboard Web Ingress (:18099 su HAOS / :8099 standalone)
  ├── Warm Pool (slot pre-riscaldati isolati)
  └── agy CLI + sessione Google OAuth persistente (/data/home)
```

---

## Guida all'Installazione su Home Assistant OS (Consigliata)

### 1. Installa l'Add-on

1. In Home Assistant vai su **Impostazioni → App (Componenti aggiuntivi) → Raccolta dei componenti aggiuntivi**.
2. Apri il menu **(⋮)** in alto a destra → **Repository**.
3. Aggiungi questo URL:
   ```text
   https://github.com/cavuminfundo/Ha-agy-bridge
   ```
4. Cerca **HA-Agy-Bridge**, clicca **Installa** e poi **Avvia**.
5. *(Consigliato)* Attiva **Avvia all'avvio** e **Mostra nella barra laterale**.

### 2. Accedi con il tuo account Google

1. Dalla pagina dell'add-on clicca **Apri interfaccia web** (oppure clicca **Antigravity Bridge** nella barra laterale).
2. Nella sezione **Autenticazione**, clicca **Avvia Login Google**.
3. Apri il link `https://...` mostrato nella pagina, completa l'accesso con il tuo account Google e incolla il codice di conferma nel campo della dashboard.
4. Attendi pochi secondi: lo stato passerà ad **Authenticated** e il Warm Pool preparerà gli slot pronti.
5. **Copia la `API Key`** mostrata nella dashboard (ti servirà al passo 4).

### 3. Installa la Custom Integration

In Home Assistant l'Add-on e la Custom Integration si installano separatamente, ma usano **lo stesso repository GitHub**:

#### Opzione A — Tramite HACS (Consigliata)
1. Apri **HACS → Menu (⋮) → Repository personalizzati**.
2. Inserisci `https://github.com/cavuminfundo/Ha-agy-bridge` e seleziona categoria **Integrazione**.
3. Cerca **Antigravity Bridge**, clicca **Scarica** e **riavvia Home Assistant**.

#### Opzione B — Manuale
1. Copia la cartella `custom_components/ha_agy_bridge` in `/config/custom_components/ha_agy_bridge`.
2. **Riavvia Home Assistant**.

### 4. Collega l'Integrazione e abilitala in Assist

1. Vai su **Impostazioni → Dispositivi e servizi**.
2. Nella sezione **Rilevato** vedrai **Antigravity Bridge** (auto-discovery mDNS): clicca **Aggiungi** (in alternativa clicca *Aggiungi integrazione → Antigravity Bridge* e inserisci host e porta `8000`).
3. Incolla la **`API Key`** copiata dalla dashboard dell'add-on e conferma.
4. Vai su **Impostazioni → Assistenti vocali**, apri la tua pipeline Assist e imposta **Antigravity Bridge** come **Agente di conversazione**.

---

## Configurazione

### Opzioni dell'Add-on

Configurabili da **Impostazioni → App → HA-Agy-Bridge → Configurazione**:

| Opzione | Default | Descrizione |
| :--- | :--- | :--- |
| `default_model` | `gemini-helium-low` | Modello predefinito usato dagli slot del Warm Pool. |
| `warm_pool_size` | `2` | Numero di processi `agy` tenuti pre-riscaldati (0–16). |
| `max_concurrent_requests` | `4` | Richieste concorrenti massime gestite dal bridge (1–32). |
| `request_timeout_s` | `60` | Timeout predefinito per singola richiesta in secondi (10–300). |
| `max_request_timeout_s` | `300` | Limite massimo server-side in secondi per l'override `timeout` per richiesta (10–600). |
| `api_port` | `8000` | Porta dell'API OpenAI-compatible. |
| `update_policy` | `manual` | Politica di aggiornamento della CLI `agy`: `manual`, `nightly`, `on_start`. |
| `log_level` | `INFO` | Livello log (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

### Scelta del Modello, System Prompt, Timeout Richiesta e Controllo HA (Integrazione HA)

In **Impostazioni → Dispositivi e servizi → Antigravity Bridge → Configura** puoi:
- Scegliere il modello tra quelli restituiti dinamicamente da `GET /v1/models` (`gemini-helium-low` consigliato per bassa latenza vocale).
- Personalizzare il **System Prompt** opzionale inviato alle conversazioni Assist.
- Selezionare quali LLM API di Home Assistant (**Controllo di Home Assistant**, `llm_hass_api`) l'agente può usare (default `Assist`; lascia vuoto per modalità solo chat).
- Configurare il **Timeout richiesta** (`request_timeout`, `10–300` secondi, default `60`), propagato per singola richiesta a `/v1/chat/completions` (limitato da `max_request_timeout_s` lato backend) mantenendo `/health` e `/v1/models` sul timeout breve predefinito.

### Vision, Allegati Immagine & `ai_task.evaluate` (`ai_task` e `conversation`)

Sia `ai_task` (`AITaskEntityFeature.GENERATE_DATA`, `SUPPORT_ATTACHMENTS` ed `EVALUATE`) che `conversation` (`ConversationEntityFeature.SUPPORT_ATTACHMENTS`) supportano allegati immagine, e `AgyBridgeAITaskEntity` implementa nativamente `ai_task.evaluate` per la valutazione batch in una sola chiamata di domande `noul`, `choice` e `score` su `state`, `attachments` o entrambi con validazione rigorosa e normalizzazione sicura delle probabilità:

- **Formati supportati**: `JPEG` (`image/jpeg`/`image/jpg`), `PNG` (`image/png`), `WebP` (`image/webp`), `GIF` (`image/gif`).
- **Limiti predefiniti**: massimo **4** immagini per richiesta, **5 MiB** per singola immagine, **12 MiB** totali per richiesta (più guardrail ASGI HTTP `413 Payload Too Large` a ~20 MiB).
- **Variabili d'ambiente backend** *(override opzionali)*:
  - `AGY_MAX_ATTACHMENTS_PER_REQUEST` (default: `4`)
  - `AGY_MAX_ATTACHMENT_BYTES` (default: `5242880` / 5 MiB)
  - `AGY_MAX_TOTAL_ATTACHMENT_BYTES` (default: `12582912` / 12 MiB)

#### Esempio: `ai_task.generate_data` con Snapshot Telecamera

```yaml
action: camera.snapshot
target:
  entity_id: camera.ingresso
data:
  filename: /media/snapshots/ingresso.jpg
---
action: ai_task.generate_data
data:
  entity_id: ai_task.antigravity_bridge_ai_task
  task_name: Analizza snapshot ingresso
  instructions: Descrivi in una breve frase chi o cosa c'è davanti alla porta d'ingresso.
  attachments:
    - media_content_id: media-source://media_source/local/snapshots/ingresso.jpg
      media_content_type: image/jpeg
```

### Aggiornamenti CLI `agy` (`update_policy`)

| Modalità | Comportamento |
| :--- | :--- |
| `manual` *(default)* | Controllo e aggiornamento avviati manualmente dalla dashboard Ingress. |
| `nightly` | Controllo e aggiornamento automatico programmato nelle ore notturne. |
| `on_start` | Verifica ed eventuale aggiornamento all'avvio del container prima di aprire il Warm Pool. |

Ogni aggiornamento viene eseguito sotto lock esclusivo con drenaggio sicuro del pool, backup atomico del binario precedente e rollback automatico in caso di errore.

### Entità Diagnostiche & `GET /health`

L'integrazione espone 8 entità diagnostiche sotto il dispositivo di servizio **Antigravity Bridge** (aggiornate ogni 30s da `GET /health` tramite cache in memoria a zero-I/O):

| Entità | Piattaforma | Descrizione |
| :--- | :--- | :--- |
| `connected` | `binary_sensor` | Raggiungibilità del bridge e stato sano di server e pool (`connectivity`). |
| `authenticated` | `binary_sensor` | Indica se la CLI `agy` ha una sessione Google OAuth attiva. |
| `cli_update_available` | `binary_sensor` | Stato aggiornamento (`device_class: update`) con attributi `installed_version` e `latest_version`. |
| `ready_slots` | `sensor` | Numero di slot `agy` pre-riscaldati attualmente pronti. |
| `active_model` | `sensor` | Modello attualmente selezionato nelle opzioni dell'integrazione HA. |
| `warm_hit_rate` | `sensor` | Percentuale (`%`) di richieste servite da slot pre-riscaldati. |
| `requests_served` | `sensor` | Numero totale di richieste servite (`total_increasing`). |
| `cli_version` | `sensor` | Versione della CLI `agy` attualmente installata. |

`GET /health` espone: `status`, `authenticated`, `ready_slots`, `warm_hits`, `on_demand_spawns`, `requests_served`, `warm_hit_rate`, `cli_version`, `cli_latest_version` e `cli_update_available`.

---

## Uso come Endpoint OpenAI-Compatible

Qualsiasi client compatibile OpenAI nella tua LAN può usare il bridge:

```bash
curl http://<IP_HOME_ASSISTANT>:8000/v1/chat/completions \
  -H "Authorization: Bearer <LA_TUA_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemini-helium-low",
    "messages": [{"role": "user", "content": "Ciao! Rispondi in una frase."}]
  }'
```

---

## Installazione Alternativa: Docker Compose Standalone

Se preferisci eseguire il bridge su un altro host Linux/Docker fuori da HAOS:

1. *(Opzionale)* Crea un file `.env` con permessi `chmod 600` e imposta `API_KEY=...` (se omesso viene generata automaticamente in `./data/config/api_key`).
2. Avvia il container:

```yaml
services:
  ha-agy-bridge:
    image: ghcr.io/cavuminfundo/ha-agy-bridge-amd64:latest
    container_name: ha-agy-bridge
    restart: unless-stopped
    network_mode: host
    environment:
      STANDALONE_MODE: "true"
      API_PORT: "8000"
      INGRESS_PORT: "8099"
      DEFAULT_MODEL: "gemini-helium-low"
      WARM_POOL_SIZE: "2"
      UPDATE_POLICY: "manual"
    volumes:
      - ./data:/data
```

In modalità standalone la dashboard Web è raggiungibile su `http://<HOST>:8099` (autenticazione tramite la stessa `API Key`).

---

## Risoluzione Problemi

- **Non vedo la schermata di login Google**: verifica che lo stato dell'add-on sia **Avviato** (pallino verde), poi clicca **Apri interfaccia web**.
- **Errore `address already in use` nei log**: controlla che nessun altro add-on in `host_network` usi la porta `8000` (puoi cambiarla in `api_port` nella configurazione dell'add-on). La porta Ingress dell'add-on su HAOS è `18099`.
- **L'integrazione non appare in *Rilevato***: verifica di aver riavviato Home Assistant dopo aver installato la Custom Integration. Puoi sempre aggiungerla manualmente da *Aggiungi integrazione → Antigravity Bridge* inserendo `127.0.0.1` (se sullo stesso HAOS) o l'IP di HAOS e porta `8000`.
- **Risposte lente alla prima richiesta**: assicurati che `warm_pool_size` sia almeno `1` o `2` e che il modello scelto nell'integrazione coincida con `default_model` dell'add-on.
- **Cambio account Google o sessione scaduta**: apri la dashboard Ingress, clicca **Logout** e ripeti **Avvia Login Google**.

---

## Licenza

Distribuito sotto licenza [MIT](LICENSE).
