# HDHive / Symedia Bridge Mechanism

This document is the durable reference for the Symedia-as-relay path used to
resolve HDHive resources. Keep it in sync when HDHive, Symedia, OpenAPI relay,
or the Bot/self-service resolver changes.

## Why This Exists

HDHive resource pages can expose a resource slug but not always a directly
usable 115 share link. Symedia may already have an authorized HDHive plugin and
can resolve or transfer the same resource. This project uses Symedia in two
ways:

- Direct bridge: this instance logs into Symedia and calls its HDHive plugin
  endpoints.
- External authorization gateway: this instance calls another trusted instance
  that owns the Symedia credentials. The local instance only stores a gateway
  URL and token.

Do not treat this as a cookie fallback. This is the supported non-cookie
bridge path for HDHive to 115 resolution.

## Runtime Resolution Flow

Primary resolver:

- `telegram_monitor._resolve_hdhive_115_url_with_note_sync`

Order of attempts:

1. Try public HDHive page parsing through `_resolve_hdhive_115_url_sync`.
2. If no public 115/ed2k link is found and direct unlock is enabled, try:
   - HDHive OpenAPI relay: `_hdhive_open_api_relay_unlock`
   - Symedia bridge: `_hdhive_symedia_bridge_resolve_115_share_url`
   - Official HDHive OpenAPI unlock: `_hdhive_open_api_unlock`
3. Return `(real_url, note)`, where successful bridge notes should say
   `Symedia 桥接：...` and include `解锁积分: N` when upstream returns points.
   Do not keep the public-link miss reason (`未解析到公开直链`) in successful
   fallback notes.

Important guardrails:

- Public ed2k links are valid results and must not be sent to 115 share resolve.
- Symedia bridge only resolves 115 resources in the HDHive link flow.
- Symedia relay responses must preserve unlock points from nested upstream
  fields such as `data.raw.points` or `unlock_points`.
- If Symedia returns old session/login text through an external gateway, the Bot
  output layer sanitizes that note before showing users.

## Symedia Bridge Config

Shared runtime config is normalized by:

- Web app: `app.app._symedia_bridge_client_config`
- Telegram resolver: `telegram_monitor._get_hdhive_symedia_bridge_config`

Direct bridge keys:

- `hdhive_symedia_bridge_enabled`
- `hdhive_symedia_bridge_base_url`
- `hdhive_symedia_bridge_username`
- `hdhive_symedia_bridge_password`
- `hdhive_symedia_bridge_cloud_type`
- `hdhive_symedia_bridge_transfer_mode`
- `hdhive_symedia_bridge_share_resolve_path`
- `hdhive_symedia_bridge_115_parent_id`
- `hdhive_symedia_bridge_115_parent_name`

External gateway keys:

- `hdhive_symedia_bridge_relay_enabled`
- `hdhive_symedia_bridge_relay_base_url`
- `hdhive_symedia_bridge_relay_token`

Gateway owner keys:

- `hdhive_symedia_bridge_relay_server_enabled`
- `hdhive_symedia_bridge_relay_public_base_url`

Direct bridge readiness requires Symedia URL, username, and password. External
gateway readiness requires gateway URL and token. Transfer readiness also
depends on `channel_115` and either local 115 transfer mode or a Symedia parent
directory ID.

## Symedia Host-Side Patch

There is also a Symedia-container-side Python patch. Do not confuse it with the
`tg-file-monitor` main program.

Tracked archive copy:

- `docs/patches/symedia_hdhive_sitecustomize.py`

Original scratch copy found during repair:

- `.codex_tmp/symedia_sitecustomize.py`

Known deployed Symedia host paths from the repair session:

- `/data/docker_app/symedia/patches/sitecustomize.py`
- `/data/docker_app/symedia/patches/hdhive_bridge_sitecustomize.py`

This file is intended to be copied into the Symedia container as
`sitecustomize.py`, so Python loads it during Symedia startup. Its purpose is to
patch Symedia's HDHive resolve path when old Symedia code still tries legacy
OpenAPI routes and is not using the newer signed HDHive client.

Important behavior:

- Builds Symedia's `HDHiveOpenClient` with `base_url`, `userid`,
  `proxy_user_key`, and `proxy_secret`.
- Signed proxy clients bypass `unlock_by_resource_url()` and call the protected
  `/resources/unlock` route directly. This avoids the client's preliminary
  `get_share()` returning 404 for resources that the user has not unlocked yet,
  while still forwarding the configured point and official-source limits.
- If the protected unlock route only acknowledges success without returning a
  cloud URL, the patch queries the now-unlocked share and, when that response
  only contains metadata, retries the idempotent unlock helper to retrieve the
  already-owned resource URL.
- A successful HDHive result may be a 115 URL, ed2k URL, or magnet URL. Preserve
  the actual direct link instead of forcing every `/resource/115/...` input to
  produce a 115 share URL.
- Endpoint-name fallback is only for 404/405 compatibility. Network timeouts,
  upstream failures, and business errors must stop immediately so the same
  resource is not resolved concurrently through every legacy route.
- Reads `proxy_user_key` from Symedia's HDHive account config.
- Reads `proxy_secret` from Symedia's `HDHIVE_PROXY_SERVER_SECRET`.
- Installs share resolve endpoint fallbacks:
  - `/api/v1/discover/hdhive/share/resolve`
  - `/api/v1/discover/share/resolve`
  - `/api/v1/plugin/hdhive/share/resolve`
  - `/api/v1/plugin/hdhive/resolve`

The patch does not store real secrets in this repository. It reads Symedia's
runtime settings inside the Symedia process. If the Symedia image changes, check
whether this patch still imports `Symedia.plugins.Hdhive.HDHiveOpenClient` and
whether the constructor still accepts `proxy_user_key` and `proxy_secret`.

Dependency status:

- Not needed when HDHive public parsing already returns a usable 115/ed2k link.
- Not needed when the project resolves through HDHive OpenAPI OAuth or the
  project's OpenAPI relay.
- Not needed when the installed Symedia version natively exposes a working
  HDHive share resolve endpoint and already signs HDHive OpenAPI requests with
  `proxy_user_key` plus `proxy_secret`.
- Needed when the successful path depends on Symedia bridge/gateway but the
  Symedia image does not natively provide the share resolve endpoint or still
  calls legacy unsigned OpenAPI routes.

The 2026-07-06 repair used this patch because the Symedia host was still
failing the old OpenAPI route/signature path. Do not remove the deployed
Symedia-side `sitecustomize.py` unless a live bridge test succeeds after
Symedia starts without it.

Current intended success path:

- The project sends the HDHive resource URL/slug to Symedia's share resolve
  endpoint and reads a returned 115 share URL.
- The `sitecustomize.py` patch exists to expose/fix those direct share resolve
  endpoints on the Symedia host.
- Resolving should not require first transferring the resource on the Symedia
  host just to extract a link. If logs mention "Symedia 主机转存提取链接", treat them
  as an older fallback path or stale runtime output, not the desired mechanism.

## Share Resolve Endpoints

The project intentionally tries multiple Symedia endpoint names because Symedia
plugin routes have changed before.

Telegram resolver list:

- `/discover/hdhive/share/resolve`
- `/discover/share/resolve`
- `/plugin/hdhive/share/resolve`

Web/self-service bridge code has the same concept through:

- `app.app._symedia_bridge_share_resolve_paths`
- `app.app._symedia_bridge_resolve_115_share_url`
- `app.app._symedia_bridge_resolve_115_share_response`

If one endpoint returns 404 or 405, try the next endpoint. Do not fail the whole
resolve until all configured/default paths are exhausted.

## External Authorization Gateway

Gateway routes are under:

- `/api/hdhive/symedia-relay/...`

The caller sends:

- `Authorization: Bearer <hsr token>`

The gateway validates token scope:

- `query` for search/status
- `resolve` for HDHive-to-share resolve
- `transfer` for Symedia-side transfer

Gateway route implementations call direct Symedia helpers on the owner instance.
That is why the owner instance still needs direct Symedia credentials even when
client instances only use `hdhive_symedia_bridge_relay_*`.

Gateway token creation is part of this mechanism and must not be dropped:

- Frontend button: `app/templates/extension_config.html`
  `hdhiveSymediaRelayCreateTokenBtn`
- Admin API: `POST /api/hdhive/symedia-relay/tokens`
- Backend route: `app.app.api_hdhive_symedia_bridge_relay_create_token`
- Token helper: `app.app._create_hdhive_symedia_bridge_relay_client`
- State file: `config/hdhive_symedia_relay_state.json`

The generated token uses the `hsr_` prefix. Only the token hash is stored; the
plain token is returned once by the create API and then must be copied into the
client instance's `hdhive_symedia_bridge_relay_token`. Owner-side admin revoke
uses `POST /api/hdhive/symedia-relay/tokens/revoke`; client self-revoke uses
`POST /api/hdhive/symedia-relay/revoke`.

## Self-Service Flow

Self-service can search and resolve through Symedia without official HDHive
OpenAPI.

Key entry points:

- `app.app._run_self_service_request_sync`
- `app.app._symedia_bridge_search_resources`
- `app.app._symedia_bridge_normalize_resource_item`
- `app.app._symedia_bridge_resolve_115_share_response`

Candidate handling:

- Search may come from HDHive OpenAPI, Symedia bridge, PanSou, or mixed sources.
- For direct HDHive resource pages, Symedia share resolve is attempted when
  configured.
- If Symedia share resolve is unavailable, do not misreport this as missing
  HDHive cookie. Continue to the configured OpenAPI relay/OAuth fallback when
  available.

## Bot Flow

Bot HDHive link handling is in:

- `app.bot_monitor._extract_hdhive_link_from_message`
- `app.bot_monitor._resolve_hdhive_115_link`
- `app.bot_monitor._sanitize_hdhive_resolve_note`

The Bot passes the current config into `telegram_monitor.current_config`, then
calls the shared resolver. Displayed notes are sanitized so external gateway
messages about stale sessions do not confuse users when Symedia bridge succeeds.

## Common Failure Map

- `SYMEDIA_RELAY_NOT_CONFIGURED`
  Missing external gateway URL or token.

- `SYMEDIA_BRIDGE_NOT_CONFIGURED`
  Direct Symedia credentials are missing on the instance that must call Symedia.
  For gateway users, this means the owner instance is not ready.

- `SYMEDIA_SHARE_RESOLVE_UNAVAILABLE`
  Symedia plugin did not provide a usable 115 share resolve endpoint. Check the
  endpoint path list, route names, and plugin response shape.

- `NOT_115_URL`
  The HDHive resource is not a 115 resource; do not force it through 115
  transfer.

- `NETWORK_ERROR`
  Usually gateway/Symedia connectivity, reverse proxy, TLS, proxy, or timeout.

## Tests To Run Before Touching This Area

Focused tests:

```bash
.venv/bin/python -m pytest tests/test_hdhive_forwarding.py tests/test_self_service_openapi_toggle.py tests/test_bot_monitor_share_link.py -q
```

Broader regression used during the 0.7.41 cleanup:

```bash
.venv/bin/python -m pytest tests/test_hdhive_checkin.py tests/test_self_service_openapi_toggle.py tests/test_self_service_season_fallback.py tests/test_hdhive_forwarding.py tests/test_ui_smoke.py tests/test_emby_gap_fill.py tests/test_bot_monitor_share_link.py -q
```

Useful grep targets:

```bash
rg -n "symedia_bridge|Symedia 桥接|symedia-relay|share/resolve|SYMEDIA_SHARE_RESOLVE_UNAVAILABLE" app telegram_monitor.py tests
```

## Change Checklist

Before changing this mechanism, verify:

- Public HDHive resolve still happens before unlock fallback.
- ed2k results remain accepted and are not treated as 115 share links.
- External gateway client mode works without direct Symedia credentials locally.
- Gateway owner mode still requires direct Symedia credentials.
- Gateway owner token creation still works through the admin API/UI, and the
  state file keeps only token hashes.
- If a deployment relies on the Symedia host-side `sitecustomize.py` patch,
  confirm the patch is still present after Symedia image/container updates.
- All share resolve endpoint fallbacks are preserved.
- Resolve notes still show `解锁积分` when upstream returns points.
- Bot output still filters stale external session notes while keeping useful
  bridge success notes.
- Self-service does not fall back to removed HDHive cookie behavior.
