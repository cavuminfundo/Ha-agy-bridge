# Architecture — HA-Agy-Bridge

HA-Agy-Bridge espone la CLI Antigravity (`agy 1.6.1`) come endpoint HTTP **OpenAI-compatible** per Home Assistant, gestendo autenticazione OAuth, aggiornamenti atomici e un **Warm Pool** di processi pre-avviati per ridurre la latenza.

## Componenti principali

- **API OpenAI-compatible (`:8000`)** — `backend/src/ha_agy_bridge/api_openai.py`: espone `/health`, `/v1/models` e `/v1/chat/completions` (streaming SSE e non-streaming) protetti da `Authorization: Bearer <api_key>`.
- **Ingress UI (`:8099`)** — `backend/src/ha_agy_bridge/api_ingress.py`: interfaccia web per stato pool/server, login interattivo `agy login --no-browser`, selezione modelli, test chat e controllo aggiornamenti. In modalità add-on accetta solo IP allowlist (`ingress_allowed_ips`); in modalità standalone richiede sessione cookie `HttpOnly`/`SameSite=Strict` con TTL di 24h (`session_ttl_s`).
- **Warm Pool** — `backend/src/ha_agy_bridge/warm_pool.py`: mantiene `warm_pool_size` (default `2`) subprocess `agy` pre-inizializzati in modalità `--print= --input-format stream-json --output-format stream-json` con refill asincrono, semaforo di concorrenza e cleanup completo del process group (`SIGTERM -> SIGKILL`).
- **Server & Auth Manager** — `agy_server.py` e `auth.py`: gestiscono lo stato del server locale `agy`, il login OAuth interattivo con timeout, il logout e il caching/parsing dei modelli disponibili (`agy models`, separati da `\t` o spazi multipli).
- **Updater con Rollback Atomico** — `updater.py`: interroga `https://antigravity.google/api/releases.json` (campo annidato `latest.cli.version`), serializza gli aggiornamenti con `asyncio.Lock`, crea backup atomico (`agy.bak`), esegue `agy update`, verifica `--version` e fa rollback automatico in caso di errore. Se non autenticato, salta il riavvio di server e warm pool.
- **Auto-Discovery mDNS/Zeroconf** — `discovery.py`: annuncia `_ha-agy-bridge._tcp.local.` sulla porta `api_port` per il pairing automatico con Home Assistant.
- **Container non-root** — `ha_agy_bridge/Dockerfile` e `rootfs/usr/src/app/run.sh`: immagine `ghcr.io/home-assistant/amd64-base-debian:bookworm`, drop privilegi a `agy:agy` (`uid/gid 1000`), directory `/data/{home,config,slots}` con permessi `0700`.
- **Custom Integration HA** — `custom_components/ha_agy_bridge/`: config flow con supporto auto-discovery Zeroconf ed entità/conversation agent OpenAI-compatible.
