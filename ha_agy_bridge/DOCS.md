# HA-Agy-Bridge — Quick Guide / Guida Rapida

## 🇬🇧 English

This add-on exposes the **Google Antigravity (`agy`) CLI** as a local OpenAI-compatible server for Home Assistant Assist, with a pre-warmed process pool for low-latency voice responses.

### First Start (Google Login)
1. Start the add-on and wait until its status is **Running**.
2. Click **Open Web UI** (you can also enable **Show in sidebar**).
3. Click **Start Google Login**, open the link in your browser, sign in, and paste the confirmation code back into the dashboard.
4. Copy the **`API Key`** displayed in the dashboard.

### Connect to Home Assistant Assist
1. Install the **Antigravity Bridge** Custom Integration via **HACS** (Custom repository: `https://github.com/cavuminfundo/Ha-agy-bridge`, category *Integration*) or copy `custom_components/ha_agy_bridge` into `/config/custom_components/`, then restart Home Assistant.
2. Go to **Settings → Devices & services**: **Antigravity Bridge** will appear under **Discovered** via mDNS.
3. Click **Add** and paste the **`API Key`** from the add-on dashboard.
4. Go to **Settings → Voice assistants** and select **Antigravity Bridge** in your Assist pipeline.

---

## 🇮🇹 Italiano

Questo add-on espone la CLI **Google Antigravity (`agy`)** come server locale OpenAI-compatible per Home Assistant Assist, con Warm Pool pre-riscaldato per risposte vocali rapide.

### Primo avvio (Login Google)
1. Avvia l'add-on e attendi che lo stato sia **Avviato**.
2. Clicca **Apri interfaccia web** (puoi anche attivare **Mostra nella barra laterale**).
3. Clicca **Avvia Login Google**, apri il link mostrato nel browser, completa l'accesso e incolla il codice di conferma nella pagina.
4. Copia la **`API Key`** mostrata nella dashboard.

### Collegamento a Home Assistant Assist
1. Installa la Custom Integration **Antigravity Bridge** tramite **HACS** (Repository personalizzato: `https://github.com/cavuminfundo/Ha-agy-bridge`, categoria *Integrazione*) oppure copia `custom_components/ha_agy_bridge` in `/config/custom_components/`, poi riavvia Home Assistant.
2. Vai su **Impostazioni → Dispositivi e servizi**: troverai **Antigravity Bridge** in **Rilevato** via mDNS.
3. Clicca **Aggiungi** e incolla la **`API Key`** copiata dalla dashboard dell'add-on.
4. Vai su **Impostazioni → Assistenti vocali** e seleziona **Antigravity Bridge** nella tua pipeline Assist.

---

## Options / Opzioni
- **`default_model`**: default model for warm slots (`gemini-helium-low`).
- **`warm_pool_size`**: pre-warmed `agy` slots kept ready (`2`).
- **`max_concurrent_requests`**: max parallel requests (`4`).
- **`api_port`**: OpenAI-compatible API port (`8000`).
- **`update_policy`**: CLI update policy (`manual`, `nightly`, `on_start`).
- **`log_level`**: log verbosity (`INFO`).
