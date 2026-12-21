<p align="center">
  <img src="ha_agy_bridge/logo.png" alt="Antigravity Bridge" width="140" />
</p>

<h1 align="center">HA-Agy-Bridge (Antigravity Bridge for Home Assistant)</h1>

<p align="center">
  <strong>🇬🇧 English</strong> | <a href="README.it.md">🇮🇹 Italiano</a>
</p>

<p align="center">
  A local OpenAI-compatible bridge connecting <strong>Google Antigravity (<code>agy</code> CLI)</strong> to <strong>Home Assistant Assist</strong>, featuring a low-latency Warm Pool, built-in Ingress dashboard, mDNS auto-discovery, and atomic CLI self-updates.
</p>

---

## Key Features

- **Home Assistant Add-on + Custom Integration in one repository**: pre-built multi-arch images (`amd64` / `aarch64`) on GHCR + **HACS**-compatible custom integration.
- **Low-Latency Warm Pool**: keeps isolated `agy` slots pre-warmed for fast voice responses in Home Assistant Assist.
- **Ingress Web Dashboard**: interactive Google OAuth login (`agy login --no-browser`), live Warm Pool status, model list, API Key copy, and CLI updater right inside Home Assistant.
- **mDNS Auto-Discovery (`_ha-agy-bridge._tcp.local.`)**: automatic discovery in *Settings → Devices & services* (no secrets broadcast over the network).
- **OpenAI-Compatible API (`/v1/models`, `/v1/chat/completions`, `/health`)**: works with Home Assistant Assist and any OpenAI-compatible client (both SSE streaming and non-streaming).
- **Native Home Assistant LLM API & Real-Time SSE Streaming**: controls exposed entities via Assist (or other registered LLM APIs) using native `ChatLog` streaming deltas (`_attr_supports_streaming = True`, tool calling loop up to 10 iterations) and a configurable `llm_hass_api` selector.
- **Vision & Image Attachments (`ai_task` + `conversation`)**: analyze camera snapshots and user-attached images (`JPEG`, `PNG`, `WebP`, `GIF`) in both Assist conversations and `ai_task.generate_data` (including alongside `structure` schemas), backed by base64 data URI validation and isolated slot materialization.
- **Structured AI Task (`GENERATE_DATA` & `EVALUATE`)**: native `AgyBridgeAITaskEntity` supporting `structure` schemas (`voluptuous-openapi` + sanitized JSON validation), image attachments, and native `ai_task.evaluate` (`noul`, `choice`, and `score` questions over `state` and/or attachments).
- **Bridge Diagnostics & Status Entities**: 8 diagnostic entities (`connected`, `authenticated`, `cli_update_available`, `ready_slots`, `active_model`, `warm_hit_rate`, `requests_served`, `cli_version`) polling `/health` every 30s (zero-I/O in-memory cache on the backend) plus native HA diagnostics export with automatic `api_key` redaction.
- **Automated CI/CD & HACS Releases**: GitHub Actions builds multi-arch GHCR images on `main` and automatically creates GitHub Releases from `ha_agy_bridge/CHANGELOG.md` on `v*` tags.

```text
Home Assistant (Assist / Voice / AI Task)
  └── Custom Integration (ha_agy_bridge)
        ├── mDNS Auto-Discovery (_ha-agy-bridge._tcp.local.)
        ├── Conversation (SSE streaming + Vision + native ChatLog tool calling)
        ├── AI Task (GENERATE_DATA + EVALUATE [noul/choice/score] + Vision + structured JSON validation)
        ├── Diagnostic Entities (connected, authenticated, cli_update_available, ready_slots, active_model, warm_hit_rate, requests_served, cli_version)
        └── OpenAI-Compatible Client (POST /v1/chat/completions, GET /v1/models, GET /health)
              │
              ▼
HA-Agy-Bridge Add-on (HAOS or Docker Compose)
  ├── OpenAI API Server (:8000, Bearer token)
  ├── Ingress Web Dashboard (:18099 on HAOS / :8099 standalone)
  ├── Warm Pool (isolated pre-warmed slots)
  └── agy CLI + persistent Google OAuth session (/data/home)
```

---

## Installation Guide on Home Assistant OS (Recommended)

### 1. Install the Add-on

1. In Home Assistant, go to **Settings → Add-ons → Add-on Store**.
2. Click the menu **(⋮)** in the top right → **Repositories**.
3. Add this repository URL:
   ```text
   https://github.com/cavuminfundo/Ha-agy-bridge
   ```
4. Find **HA-Agy-Bridge**, click **Install**, then click **Start**.
5. *(Recommended)* Enable **Start on boot** and **Show in sidebar**.

### 2. Sign in with your Google Account

1. From the add-on page, click **Open Web UI** (or click **Antigravity Bridge** in the sidebar).
2. In the **Authentication** section, click **Start Google Login**.
3. Open the `https://...` link shown in the UI, sign in with your Google account, and paste the confirmation code back into the dashboard field.
4. Wait a few seconds: the status will switch to **Authenticated** and the Warm Pool will pre-warm its slots.
5. **Copy the `API Key`** shown in the dashboard (you will need it in Step 4).

### 3. Install the Custom Integration

In Home Assistant, Add-ons and Custom Integrations are installed separately, using **the same GitHub repository**:

#### Option A — Via HACS (Recommended)
1. Open **HACS → Menu (⋮) → Custom repositories**.
2. Enter `https://github.com/cavuminfundo/Ha-agy-bridge` and choose category **Integration**.
3. Search for **Antigravity Bridge**, click **Download**, and **restart Home Assistant**.

#### Option B — Manual
1. Copy `custom_components/ha_agy_bridge` into `/config/custom_components/ha_agy_bridge`.
2. **Restart Home Assistant**.

### 4. Pair the Integration and Enable in Assist

1. Go to **Settings → Devices & services**.
2. Under **Discovered**, you should see **Antigravity Bridge** (via mDNS): click **Add** (or click *Add Integration → Antigravity Bridge* and enter host and port `8000`).
3. Paste the **`API Key`** copied from the add-on dashboard and submit.
4. Go to **Settings → Voice assistants**, open your Assist pipeline, and select **Antigravity Bridge** as the **Conversation agent**.

---

## Configuration

### Add-on Options

Configurable under **Settings → Add-ons → HA-Agy-Bridge → Configuration**:

| Option | Default | Description |
| :--- | :--- | :--- |
| `default_model` | `gemini-helium-low` | Default model pre-warmed by the Warm Pool. |
| `warm_pool_size` | `2` | Number of pre-warmed `agy` slots kept ready (0–16). |
| `max_concurrent_requests` | `4` | Maximum concurrent requests served by the bridge (1–32). |
| `request_timeout_s` | `60` | Default per-request execution timeout in seconds (10–300). |
| `max_request_timeout_s` | `300` | Server-side upper bound in seconds for per-request `timeout` overrides (10–600). |
| `api_port` | `8000` | Port for the OpenAI-compatible API. |
| `update_policy` | `manual` | `agy` CLI update policy: `manual`, `nightly`, `on_start`. |
| `log_level` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

### Model Selection, System Prompt, Request Timeout & Home Assistant Control (HA Integration)

Under **Settings → Devices & services → Antigravity Bridge → Configure**, you can:
- Select any model dynamically returned by `GET /v1/models` (`gemini-helium-low` is recommended for low-latency voice).
- Set an optional **System Prompt** for Assist conversations.
- Choose which Home Assistant LLM APIs (**Control Home Assistant**, `llm_hass_api`) the agent can invoke (defaults to `Assist`; leave empty for chat-only mode).
- Configure the **Request timeout** (`request_timeout`, `10–300` seconds, default `60`), propagated per request to `/v1/chat/completions` (clamped by `max_request_timeout_s` on the backend) while keeping `/health` and `/v1/models` on the short default timeout.

### Vision, Image Attachments & `ai_task.evaluate` (`ai_task` & `conversation`)

Both `ai_task` (`AITaskEntityFeature.GENERATE_DATA`, `SUPPORT_ATTACHMENTS`, and `EVALUATE`) and `conversation` (`ConversationEntityFeature.SUPPORT_ATTACHMENTS`) support image attachments, and `AgyBridgeAITaskEntity` natively implements `ai_task.evaluate` for single-shot batch evaluation of `noul`, `choice`, and `score` questions over `state`, `attachments`, or both with strict probability validation and normalization:

- **Supported formats**: `JPEG` (`image/jpeg`/`image/jpg`), `PNG` (`image/png`), `WebP` (`image/webp`), `GIF` (`image/gif`).
- **Default limits**: up to **4** images per request, **5 MiB** per image, **12 MiB** total attachment payload per request (and an ASGI HTTP `413 Payload Too Large` guard at ~20 MiB).
- **Backend environment variables** *(optional overrides)*:
  - `AGY_MAX_ATTACHMENTS_PER_REQUEST` (default: `4`)
  - `AGY_MAX_ATTACHMENT_BYTES` (default: `5242880` / 5 MiB)
  - `AGY_MAX_TOTAL_ATTACHMENT_BYTES` (default: `12582912` / 12 MiB)

#### Example: `ai_task.generate_data` with Camera Snapshot

```yaml
action: camera.snapshot
target:
  entity_id: camera.front_door
data:
  filename: /media/snapshots/front_door.jpg
---
action: ai_task.generate_data
data:
  entity_id: ai_task.antigravity_bridge_ai_task
  task_name: Analyze front door snapshot
  instructions: Describe who or what is at the front door in one short sentence.
  attachments:
    - media_content_id: media-source://media_source/local/snapshots/front_door.jpg
      media_content_type: image/jpeg
```

### `agy` CLI Update Policies (`update_policy`)

| Policy | Behavior |
| :--- | :--- |
| `manual` *(default)* | Updates are checked and triggered manually from the Ingress dashboard. |
| `nightly` | Automatic scheduled check and update overnight. |
| `on_start` | Checks and updates at container startup before warming the pool. |

Every update runs under an exclusive lock with safe pool draining, atomic backup of the previous binary, and automatic rollback on failure.

### Diagnostic Entities & `GET /health`

The integration exposes 8 diagnostic entities under the **Antigravity Bridge** service device (polled every 30s from `GET /health` using a zero-I/O in-memory cache):

| Entity | Platform | Description |
| :--- | :--- | :--- |
| `connected` | `binary_sensor` | Bridge reachability and healthy pool/server state (`connectivity`). |
| `authenticated` | `binary_sensor` | Whether the `agy` CLI has an active Google OAuth session. |
| `cli_update_available` | `binary_sensor` | Update status (`device_class: update`) with `installed_version` and `latest_version` attributes. |
| `ready_slots` | `sensor` | Number of pre-warmed `agy` slots currently ready. |
| `active_model` | `sensor` | Model currently configured in the HA integration options. |
| `warm_hit_rate` | `sensor` | Percentage (`%`) of requests served by pre-warmed slots. |
| `requests_served` | `sensor` | Total number of requests served (`total_increasing`). |
| `cli_version` | `sensor` | Installed `agy` CLI version string. |

`GET /health` returns: `status`, `authenticated`, `ready_slots`, `warm_hits`, `on_demand_spawns`, `requests_served`, `warm_hit_rate`, `cli_version`, `cli_latest_version`, and `cli_update_available`.

---

## Using as a Generic OpenAI-Compatible Endpoint

Any OpenAI-compatible client on your LAN can query the bridge:

```bash
curl http://<HOME_ASSISTANT_IP>:8000/v1/chat/completions \
  -H "Authorization: Bearer <YOUR_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemini-helium-low",
    "messages": [{"role": "user", "content": "Hello! Reply in one sentence."}]
  }'
```

---

## Alternative Installation: Standalone Docker Compose

If you prefer running the bridge on another Linux/Docker host outside HAOS:

1. *(Optional)* Create a `.env` file (`chmod 600`) with `API_KEY=...` (if omitted, one is auto-generated in `./data/config/api_key`).
2. Start the container:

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

In standalone mode, the Web Dashboard is served at `http://<HOST>:8099` (sign in using the same `API Key`).

---

## Troubleshooting

- **Cannot see the Google login screen**: make sure the add-on status is **Running** (green), then click **Open Web UI**.
- **`address already in use` in logs**: check that no other `host_network` add-on uses port `8000` (you can change `api_port` in the add-on configuration). The add-on Ingress port on HAOS is `18099`.
- **Integration not auto-discovered**: make sure you restarted Home Assistant after installing the Custom Integration. You can always add it manually via *Add Integration → Antigravity Bridge* using `127.0.0.1` (same HAOS host) or your HAOS IP and port `8000`.
- **Slow first response**: make sure `warm_pool_size` is at least `1` or `2` and the integration's selected model matches `default_model` in the add-on.
- **Switching Google accounts or expired session**: open the Ingress dashboard, click **Logout**, and run **Start Google Login** again.

---

## License

Released under the [MIT](LICENSE) license.
