# HA-Agy-Bridge — Guida Rapida

Questo add-on espone la CLI **Google Antigravity (`agy`)** come server locale OpenAI-compatible per Home Assistant Assist, con Warm Pool pre-riscaldato per risposte vocali rapide.

## Primo avvio (Login Google)

1. Avvia l'add-on e attendi che lo stato sia **Avviato**.
2. Clicca **Apri interfaccia web** (puoi anche attivare **Mostra nella barra laterale**).
3. Clicca **Avvia Login Google**, apri il link mostrato nel browser, completa l'accesso e incolla il codice di conferma nella pagina.
4. Copia la **`API Key`** mostrata nella dashboard.

## Collegamento a Home Assistant Assist

1. Installa la Custom Integration **Antigravity Bridge** (via **HACS** aggiungendo il repository personalizzato `https://github.com/cavuminfundo/Ha-agy-bridge`, categoria *Integrazione*, oppure copiando `custom_components/ha_agy_bridge` in `/config/custom_components/`) e riavvia Home Assistant.
2. Vai su **Impostazioni → Dispositivi e servizi**: troverai **Antigravity Bridge** rilevata automaticamente via mDNS.
3. Clicca **Aggiungi** e incolla la **`API Key`** copiata dalla dashboard dell'add-on.
4. Vai su **Impostazioni → Assistenti vocali** e seleziona **Antigravity Bridge** nella tua pipeline Assist.

## Opzioni principali

- **`default_model`**: modello predefinito per gli slot caldi (default `gemini-helium-low`, consigliato per bassa latenza).
- **`warm_pool_size`**: numero di processi `agy` mantenuti pronti in memoria (default `2`).
- **`max_concurrent_requests`**: massimo di richieste parallele (default `4`).
- **`api_port`**: porta dell'endpoint OpenAI-compatible (default `8000`).
- **`update_policy`**: modalità aggiornamento CLI `agy` (`manual`, `nightly`, `on_start`).
- **`log_level`**: livello di dettaglio dei log (`INFO` consigliato).
