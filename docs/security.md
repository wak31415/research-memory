# Security

mem is designed to run as a local service you own. The defaults are safe; every
way of loosening them is opt-in and listed here.

## Network exposure and authentication

Loopback clients require no token: the v1 server trusts a loopback socket peer.

To listen on another interface, first set a non-empty token in
`<vault>/.mem/config.toml`, then pass a host explicitly:

```toml
[server]
host = "0.0.0.0"
port = 6363
token = "replace-with-a-long-random-secret"
```

```bash
mem serve --vault /path/to/vault --host 0.0.0.0
export MEM_URL=http://server.example:6363
export MEM_TOKEN=replace-with-a-long-random-secret
```

The server intentionally refuses a non-loopback bind without a configured
bearer token:

```text
error: refusing to bind non-localhost without a token
```

Prefer an SSH tunnel or a private overlay network over exposing the port at all.

Two things to avoid:

- **Do not put mem behind a local reverse proxy or sidecar** unless that proxy
  independently authenticates every request. Because the server trusts a
  loopback socket peer, proxy-forwarded remote traffic would otherwise appear
  local.
- **Do not send the bearer token over unencrypted remote HTTP.** Use an SSH
  tunnel, Tailscale, or a TLS-terminating authenticated gateway.

Proxy-aware authentication and startup enforcement are on the roadmap and
tracked in the [issue tracker](https://github.com/wak31415/research-memory/issues).

The same token authenticates the HTTP API and the MCP endpoint at `/mcp`.

## Plugin trust

Plugins are ordinary Python packages that run **in the server process**, with
the same filesystem and network privileges as `mem`. They are not sandboxed —
the trust model is pip's. Only install packages you trust.

Installed plugins are pinned in `<vault>/.mem/plugins.toml`, which records the
source and version of each one, so what a vault expects to load is auditable:

```bash
mem plugin list --vault /path/to/vault
```

Plugin URLs must use HTTPS; a plain `http://` source is refused.

## Credentials

No integration stores a secret in `config.toml`. Every credential is named
indirectly, by the environment variable that holds it:

| Integration | Config key | Environment variable |
|---|---|---|
| Notion | `[storage.notion] token_env`, `parent_page_id_env` | `NOTION_API_TOKEN`, `NOTION_PARENT_PAGE_ID` |
| Zotero | `[plugin.zotero] api_key_env` | `ZOTERO_API_KEY` |
| Zotero WebDAV | `webdav_url_env`, `webdav_username_env`, `webdav_password_env` | your choice |
| OpenAI-compatible embeddings | — | `OPENAI_API_KEY`, `MEM_OPENAI_BASE_URL` |
| Paper digest (API mode) | `[plugin.paper.digest] api_key_env` | `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` |

Live plugin tests load `.env` programmatically and are skipped unless explicitly
opted into; secrets are never logged.

The Marker ingestion path never calls a cloud LLM and never requires an API key.
Paper digests do, and only in `[plugin.paper.digest] mode = "api"` — with
`execution = "agent"` the provider's hosted public web search is enabled; it does
not inspect local or private repositories, and `execution = "call"` sends only
the Marker Markdown.
