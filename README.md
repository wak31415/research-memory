# mem

mem is a portable semantic memory layer for research work: it stores memory
as markdown files in a folder you own, maintains a derived index for hybrid
full-text + vector search, and exposes a small stable verb set (`save`,
`search`, `list`, `read`, `edit`, `link`, `forget`) identically through a
CLI, an HTTP API, and MCP tools. See
`docs/superpowers/specs/2026-07-21-mem-v1-design.md` for the full design.
Status: v1 under construction.

## HTTP deployment security

The v1 HTTP server is intended for direct localhost access. For access from
another machine, keep the server on a trusted private path such as Tailscale or
an SSH tunnel.

- Do not expose mem through a local reverse proxy or sidecar unless that proxy
  independently authenticates every request. The v1 server trusts a loopback
  socket peer, so proxy-forwarded remote traffic would otherwise appear local.
- Do not send the bearer token over unencrypted remote HTTP. Use an SSH tunnel,
  Tailscale, or a TLS-terminating authenticated gateway.
- A non-localhost bind must have a bearer token configured.

Proxy-aware authentication and startup enforcement are tracked in
[issue #72](https://github.com/wak31415/research-memory/issues/72).
