# @securo/plugin-sdk (bridge major 1)

The client side of Securo's plugin page bridge (ADR 0097, from
[issue #2113](https://github.com/securo-finance/securo/issues/2113)).
`securo-plugin-sdk.js` is a dependency-free script a plugin bundles into its
own page entry (`ui/dist/index.js`). It is not loaded from Securo at runtime:
pages bring every library and script they need.

## Protocol

The page runs in an `<iframe sandbox="allow-scripts">` without
`allow-same-origin`. Its CSP allows only its own inline script and stylesheet
(by SHA-256 hash) and blocks every network request (`connect-src 'none'`).

1. The page posts `{ source: 'securo-plugin', type: 'hello', sdkMajor: 1 }`.
2. The host answers `{ source: 'securo-host', type: 'init', payload: context }`
   when it speaks that major, or `{ type: 'unsupported', payload: { supported } }`.
3. Context (also pushed again as `{ type: 'context', payload }` when it changes):

   ```json
   {
     "sdkMajor": 1,
     "page": { "pluginId": "owner/name", "pageKey": "home" },
     "lang": "en",
     "dir": "ltr",
     "privacyMode": false,
     "role": "owner",
     "canWrite": true,
     "canManage": true,
     "workspaceId": "…",
     "theme": { "mode": "light", "tokens": { "--background": "…", "--primary": "…" } }
   }
   ```

4. Requests are `{ type: 'request', id, method, params }` and are answered
   with `{ type: 'response', id, ok, result | error: { message } }`.

| Method | Params | Allowed when |
| --- | --- | --- |
| `store.get` | `collection`, `key` | plugin is installed in the workspace (record or `null`) |
| `store.list` | `collection`, `prefix?`, `limit?` (≤ 500) | same |
| `store.put` | `collection`, `key`, `data`, `expected_version?` | member can write |
| `store.delete` | `collection`, `key`, `expected_version?` | member can write |
| `action.call` | `name`, `args` | action is in the manifest; `writes` actions need write access |
| `api.get` | `path` (`/api/...`) | read scope the manifest's `api_scopes` declare |
| `navigate` | `to` (in-app path) | always |

`toast` (`{ message, kind }`) and `resize` (`{ height }`) are one-way messages.

The host validates each request against the installed manifest and the
member's current role; the backend checks them again. The page never sees the
user's token.
