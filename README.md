# HA-Agy-Bridge (Antigravity Bridge per Home Assistant)

Bridge locale compatibile OpenAI per integrare **Google Antigravity (`agy` CLI)** come **Conversation Agent** in Home Assistant, con warm pool di processi per risposte vocali a bassa latenza, UI web Ingress e auto-discovery mDNS.

## Panoramica dell'architettura

```text
Home Assistant (Assist / Voice)
  └── Custom Integration (ha_agy_bridge)
        ├── Auto-Discovery mDNS (_ha-agy-bridge._tcp.local.)
        └── Client OpenAI-compatible (POST /v1/chat/completions, GET /v1/models)
              │
              ▼
Backend Bridge (HA Add-on o Docker Compose)
  ├── FastAPI API Server (:8000, protetto da Bearer token)
  ├── Ingress Web UI (:8099, login OAuth, stato, modelli, updater)
  ├── Warm Pool (slot pre-riscaldati per minimizzare la latenza)
  └── agy CLI + sessione Google OAuth persistente (/data/home)
```

- **Backend / Add-on**: espone `/v1/models` e `/v1/chat/completions` su porta `8000` (autenticazione `Authorization: Bearer <token>`), più la dashboard Ingress su porta `8099`.
- **Warm Pool**: mantiene pronti gli slot di esecuzione `agy` isolati in directory dedicate, riducendo il tempo di risposta per comandi vocali Assist.
- **Auto-Discovery mDNS**: annuncia il servizio `_ha-agy-bridge._tcp.local.` con i metadati `version`, `api_port` e `ingress_slug` (nessun segreto viene trasmesso via mDNS).
- **Custom Integration**: `custom_components/ha_agy_bridge` aggiunge l'entità Conversation selezionabile nelle pipeline Assist.

---

## Installazione

### Opzione A: Home Assistant Add-on (Repository Custom)

1. In Home Assistant apri **Impostazioni → Componenti aggiuntivi → Raccolta dei componenti aggiuntivi → Menu (⋮) → Repository**.
2. Aggiungi l'URL del repository Git del progetto.
3. Installa l'add-on **Antigravity Bridge**, verifica le opzioni desiderate (`default_model`, `warm_pool_size`, `update_policy`) e avvialo.
4. Apri la **UI Web** dell'add-on (Ingress) per completare il login Google e copiare la chiave API generata automaticamente in `/data/config/api_key`.

### Opzione B: Docker Compose Standalone

Se vuoi specificare una chiave API personalizzata invece di usare quella generata automaticamente in `/data/config/api_key`, crea un file `.env` con permessi `chmod 600` e definisci la variabile d'ambiente `API_KEY` al suo interno.

Avvia il container con `docker compose`:

```yaml
services:
  ha-agy-bridge:
    build: .
    container_name: ha-agy-bridge
    restart: unless-stopped
    network_mode: host
    env_file:
      - .env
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

> `network_mode: host` consente al responder mDNS di annunciare il servizio sulla rete locale verso Home Assistant. In alternativa usa `ports: ["8000:8000", "8099:8099"]` e configura l'integrazione manualmente.

---

## Login Google OAuth (`agy login --no-browser`)

La sessione Google viene salvata in `/data/home` e gestita dalla UI Ingress:

1. Apri la **UI Ingress** dell'add-on (o `http://<HOST_BRIDGE>:8099` in modalità standalone).
2. Nella sezione **Autenticazione**, clicca **Avvia Login Google** (esegue `agy login --no-browser` lato server).
3. Copia o apri il link `https://...` mostrato nella UI nel tuo browser e completa l'accesso Google.
4. La UI aggiorna automaticamente lo stato a **Authenticated** non appena il token viene salvato.

---

## Pairing con la Custom Integration in Home Assistant

1. Copia la cartella `custom_components/ha_agy_bridge` nella directory `config/custom_components/ha_agy_bridge` di Home Assistant e riavvia Home Assistant.
2. **Auto-Discovery mDNS (consigliato)**:
   - Home Assistant rileva automaticamente `_ha-agy-bridge._tcp.local.` in **Impostazioni → Dispositivi e servizi**.
   - Clicca **Configura**, verifica `Host` e `Porta API` precompilati e incolla la `API Key`.
3. **Configurazione manuale (fallback)**:
   - Vai su **Impostazioni → Dispositivi e servizi → Aggiungi integrazione → Antigravity Bridge**.
   - Inserisci `Host`, `Porta API` (default `8000`), `Usa HTTPS` e `API Key`.
4. Vai su **Impostazioni → Assistenti vocali** e seleziona **Antigravity Bridge** come agente di conversazione nella tua pipeline Assist.

---

## Configurazione modelli e aggiornamenti CLI

### Scelta del modello

Dalle **Opzioni** dell'integrazione in Home Assistant puoi scegliere il modello (popolato dinamicamente da `GET /v1/models`) e impostare un **System Prompt** opzionale:

- `gemini-helium-low` (predefinito): ottimizzato per risposte rapide su assistente vocale Assist.
- Altri modelli supportati dalla CLI `agy` restano selezionabili dal menu a tendina (o inseribili manualmente se il bridge è momentaneamente offline).

### Modalità di aggiornamento `agy` (`update_policy`)

Configurabile nelle opzioni dell'add-on o tramite variabile d'ambiente `UPDATE_POLICY`:

| Modalità | Comportamento |
| :--- | :--- |
| `manual` *(default)* | Nessun aggiornamento automatico; l'update viene avviato manualmente dalla UI Ingress. |
| `nightly` | Controllo e aggiornamento automatico programmato nelle ore notturne. |
| `on_start` | Verifica ed eventuale aggiornamento all'avvio del container prima di aprire il warm pool. |

Ogni aggiornamento avviene sotto lock esclusivo con drenaggio sicuro del pool, backup atomico del binario precedente e rollback automatico in caso di errore.
