# 0097. Plugin pages, a workspace store, actions and AI completions

- Status: Proposed
- Date: 2026-12-19
- Origin: #2113 (plugin pages, store and actions), #2581 (per-workspace plugin store)
- Extends: [0012](0012-authentication.md), [0014](0014-ai-agents-module.md), [0015](0015-plugins.md)

## Context

Plugins can draw UI today only through Securo's own components: themes are
colors, and reports and widgets return a data-only view (ADR 0028). That fits
read-only views. It doesn't fit a workflow where the user edits things and
calls plugin logic back and forth, such as reviewing AI suggestions for
transactions and accepting or declining each one with feedback.

Three things were missing:

- a page a plugin can render itself, without running with the user's session;
- somewhere in the workspace for a plugin to keep its own records between
  calls, written by the plugin and by the person's decisions;
- a way for a page to ask the plugin's code to do work, with a token limited
  to the manifest's declared scopes and the caller's role.

A plugin also had no way to use the workspace's own AI agent: plugin tokens
could not reach `/api/agents`, and a plugin bringing its own provider key
would neither use the agent configured in Securo nor stay free of extra
outbound hosts. The transaction-suggestions plugin needs one text completion
from the workspace's agent and nothing else from the agents module.

## Decision

### Pages

- `contributes.pages` lists pages: `key`, `title`, `description`, `entry`
  (a JS file such as ui/dist/index.js, inside the code archive), optional
  `style` (a CSS file such as ui/dist/index.css) and optional
  `nav: {section, icon}`. A page needs a `runtime`; the bundle ships in the
  release archive, pinned by commit and sha256 like any plugin code.
- Securo serves a page's JS/CSS from the installed commit
  (`app/plugins/pages.py`, through the runner's `GET /plugins/{owner}/{name}/file`).
  Both are embedded inline in an `<iframe sandbox="allow-scripts">` with no
  `allow-same-origin`: an opaque origin with no cookies, storage or token.
  The frame's CSP allows only the bundle's inline script and stylesheet by
  SHA-256 hash, allows `data:` images, and sets `connect-src 'none'`,
  `form-action 'none'` and `base-uri 'none'`. `</script` and `</style`
  sequences are escaped before embedding.
- The route is `/p/:owner/:name/:page`; pages with `nav` appear in the
  sidebar after the links of the section they name (or under a Plugins section).
- **The bridge.** The page talks to the host with `postMessage`: `hello`
  (with the SDK major, currently 1) / `init` + `context` pushes (theme CSS
  variables, language, direction, privacy mode, role, `canWrite`, `canManage`,
  workspace), `request` / `response` for calls, and one-way `toast` and
  `resize`. The host checks every request against the installed manifest and
  the member's role: store read/write, manifest actions (a `writes` action
  needs write access), and `api.get` only for read paths the manifest's
  `api_scopes` cover. The page never receives a token. The client is
  `packages/plugin-sdk/securo-plugin-sdk.js`.

### Store

- One table, `plugin_records` (`workspace_id`, `plugin_id`, `collection`,
  `key`, `data` JSON, `version`, timestamps; unique on the first four), is
  the per-workspace, per-plugin document store. Caps: 64 KB per document,
  5,000 records and 50 collections per plugin and workspace. `version` bumps
  on every write and `expected_version` refuses a stale overwrite; `0` means
  "only if absent".
- Plugin code reads and writes it at `/api/plugin-store/{collection}[/{key}]`
  with a plugin token (`AccessToken.plugin_id`); the routes refuse sessions
  and personal tokens, and writes use `current_writable_workspace`.
- A page reaches the same records through session routes on
  `/api/plugins/{owner}/{name}/records/...` (never open to access tokens).
- Removing a plugin deletes its records unless the person ticks "Keep the
  plugin's saved data" (`keep_records` on apply). Records are part of
  workspace backups (formatted like any other workspace table).

### Actions

- `contributes.actions` lists `{key, name?, description?, writes}`. An action
  needs a runtime. A page calls it at
  `POST /api/plugins/{owner}/{name}/actions/{key}`.
- The backend (`app/plugins/actions.py`) mints a short-lived token (at least
  120 s, always outliving its own call), limited to `plugin_id`, the member's
  role and the manifest's declared scopes with write scopes removed for a
  viewer (possibly empty), runs the plugin's `action(params, context)` in the
  runner with `params = {name, args, role, can_write}` and
  `context.securo = {api_url, workspace_id, plugin_id, timezone, token}`, then
  revokes the token. `writes: true` actions require write access before the
  runner is called; read-only actions run for viewers with a read-only token.
  A plugin failure returns 502 (504 on timeout) with token values masked.
- How long one action may run is `PLUGIN_ACTION_TIMEOUT_SECONDS` (60 s by
  default, 30–600), which the runner caps with `PLUGINS_CALL_TIMEOUT` and
  `PLUGINS_MAX_CALL_TIMEOUT`; an explicit longer call is allowed up to the
  latter so a slow provider doesn't pin the plugin's slot forever. The frontend
  nginx config gives that route (`/api/plugins/{owner}/{name}/actions/{key}`)
  a matching `proxy_read_timeout`, because its 60 s default would turn a long
  analysis into a 504.

### AI completions for plugins

- New access-token resource `ai` (`/api/plugin-ai`): `ai:write` runs a
  completion, `ai:read` lists agents. The router mounts only with
  `AGENTS_ENABLED`.
- `GET /api/plugin-ai/agents` lists the caller's own, non-archived,
  non-managed agents, or the managed assistant's row on a managed instance.
- `POST /api/plugin-ai/complete` takes `{agent_id?, system?, prompt,
  max_output_tokens?, temperature?, timeout_seconds?}` and returns
  `{text, agent_id, agent_name, usage, latency_ms}`; provider and model are
  never exposed. It resolves the agent like chat (`_provider_and_model_for`),
  uses the agent's system prompt followed by the plugin's, offers no tools,
  keeps no conversation, times out after `PLUGIN_AI_TIMEOUT_SECONDS` (45 s by
  default, 10–600) — a plugin may ask for a different bound within that range
  per request, which is how a plugin offers its users a longer timeout for
  slow providers — records usage with `kind="plugin"` under the agent's owner,
  and on a managed instance only runs the managed assistant and hides provider
  errors. `check_assistant_message` and the monthly usage count include
  `kind="plugin"` rows, so plugin completions share the account's assistant
  allowance. A dedicated rate limit bucket (`plugin_ai`) uses the chat's
  per-minute ceiling.
- Reading the user's own profile or another member's agents is not possible:
  self-hosted only the caller's own agents answer.

### Tokens and consent

- `access_tokens.plugin_id` (migration 172, backfilled from
  `plugin_connections.access_token_id`) marks plugin tokens. Connection
  tokens and action tokens set it; personal tokens do not.
- Manifest validation accepts `pages` and `actions` (and the `ai:*` scopes);
  the install/update preview and plugin detail list the pages, actions
  (read-only or writes), the declared AI scope and how many store records the
  plugin keeps. `/api/plugins/...` stays closed to access tokens.

## Consequences

- A plugin can now ship its own editable UI, keep per-workspace data and run
  code on demand, while the page itself stays sandboxed and never holds a
  credential. It can also ask the workspace's AI agent for completions
  without its own provider key or external host.
- A plugin's page and actions depend on the plugin runner, like code reports.
- Runner calls stay one at a time per plugin (the existing per-plugin lock):
  a long sync still delays an action; per-workspace call lanes are future work.
- Pages bring their own bundled code and styles; Securo does not run npm or
  verify that a committed bundle matches its source.
- Plugin records ride along with workspace backups as a regular data entity,
  and are kept or deleted on removal by the person's choice.
- `ai:read` exists alongside `ai:write` because scopes derive from resources;
  only `ai:write` is needed by a plugin that runs completions.

## Enforced by

`backend/tests/test_plugin_pages_store_actions.py` (manifest contract, page
bundle escaping and CSP hashes, store round-trips, versions, limits and
isolation, action tokens and role gates, keep/delete records on removal),
`backend/tests/test_plugin_ai.py` (agent selection, usage, scopes, prompt
limits, provider errors, quota counting) and
`backend/tests/test_plugin_runner.py` (file serving), plus
`frontend/src/lib/plugin-bridge.test.ts`,
`frontend/src/lib/plugin-scopes.test.ts`,
`frontend/src/lib/plugin-nav.test.ts` and
`frontend/src/components/plugin-page-frame.test.tsx` (the bridge, permissions
and frame).
