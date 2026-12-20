# Changelog

## 0.1.1

- Move HAOS Ingress port from `8099` to `18099` to prevent collisions with other `host_network` add-ons.
- Add sidebar panel title (`Antigravity Bridge`) and icon (`mdi:robot-outline`).
- Add transparent PNG add-on icon, logo, and bilingual documentation (`DOCS.md`).

## 0.1.0

- Initial release of HA-Agy-Bridge add-on and Home Assistant Custom Integration.
- OpenAI-compatible API (`/v1/models`, `/v1/chat/completions`, SSE streaming) backed by `agy` CLI 1.6.1+ with Warm Pool.
- Built-in Ingress Web UI with interactive Google OAuth login (`agy login --no-browser`), model selector, and atomic CLI updater with rollback.
- mDNS auto-discovery (`_ha-agy-bridge._tcp.local.`) and multi-arch (`amd64`, `aarch64`) GHCR images.
