# Roadmap — HA-Agy-Bridge

## Completato
- [x] **MVP Core**: Warm Pool 2 slot (`agy 1.6.1 stream-json`), API OpenAI-compatible `:8000`, Ingress UI `:8099`, mDNS/Zeroconf, Updater con rollback atomico, container Debian Bookworm non-root `agy:agy`, Custom Integration HA.
- [x] **Verifica E2E Live**: login OAuth persistente, 23 modelli rilevati, latenza Warm Pool (`~1.77s` non-streaming, `~1.68s` TTFT streaming), `warm_hits=2`, `on_demand_spawns=0`, mDNS attivo in LAN.
- [x] **Fix `agy 1.6.1`**: rimozione `--server` in `--print=`, parsing tab-separated di `agy models`, lettura `latest.cli.version` in `releases.json`, unwrap `payload["result"]` per `usage`/`error`/`response`.
- [x] **Hardening & Advisory Sentinel**: TTL sessioni standalone (24h, `time.monotonic()`), skip restart post-update se non autenticato, `PATH` runtime minimale nel `Dockerfile`.

## Prossimi Step
- [ ] **Pairing Home Assistant (Opzione A — immediata)**: installare `custom_components/ha_agy_bridge` su Home Assistant e collegarsi al bridge già attivo in LAN via auto-discovery mDNS `_ha-agy-bridge._tcp.local.`.
- [ ] **Add-on Store / GHCR (Opzione B — futura)**: pubblicazione repository su GitHub, workflow CI per build multi-arch (`amd64`/`aarch64`) su GHCR e campo `image:` in `ha_agy_bridge/config.yaml` (evitando vendoring duplicato).
