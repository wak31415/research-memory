# mem-zotero

mem-zotero is a first-party plugin for [`mem`](../..), a
portable semantic memory layer for research work. It files papers into
Zotero: a handler on the `paper.ingested` event creates-or-finds the item
(dedupe by DOI/arXiv id), attaches the PDF, and files it into a collection
(default from config, overridable per ingest). Missing collections are
created on demand. The Zotero item key is written back into the paper
entity's `zotero:` namespaced fields, and the plugin emits
`zotero.item.added`. See mem's design spec, §12 (mem-zotero), for the
full contract.

New producers should include `pdf_artifact_id` in `paper.ingested`. The
job resolves that declaration through mem's configured `ArtifactStore` and
copies its bytes into the configured Zotero PDF attachment backend. This
does not make Zotero or WebDAV a mem `ArtifactStore`: the source PDF and
other artifacts remain in mem's configured store. Legacy `pdf_path`
payloads remain supported for one compatibility release and create a
linked-file attachment.

This plugin is one leg of mem's composition story: `mem paper ingest` →
`paper.ingested` → {Zotero filing, summary subagent} — three independent
pieces, zero orchestration code. mem-zotero only ever *adds* papers to
Zotero (mem → Zotero); importing an existing library (Zotero → mem) is
out of scope for v1.

**Status: not yet published.** There is no PyPI package or tagged release;
the package is developed in the `plugins/mem-zotero` workspace member.

## Setup

```bash
uv sync
```

Then add a `[plugin.zotero]` table to your vault's `.mem/config.toml`:

| key | required | meaning |
| --- | --- | --- |
| `api_key_env` | yes (for web writes) | name of the environment variable holding your Zotero API key — the plugin reads the key via this indirection, never from config directly |
| `library_id` | yes (for web writes) | your Zotero user (or group) library id — **numeric**, e.g. `"1234567"`. It is shown at [zotero.org/settings/keys](https://www.zotero.org/settings/keys) as *"Your userID for use in API calls"* (a group's id is the number in its group URL). Your Zotero **username** is not a library id: it sits next to the key on that page, but filing with it only produces opaque `400`s, so a non-numeric value is rejected as a misconfiguration up front |
| `default_collection` | no (default `"mem"`) | collection new items are filed into when the ingest payload doesn't specify one |
| `pdf_attachment_backend` | no (default `"zotero"`) | where the PDF copy attached to Zotero is stored: `"zotero"` or `"webdav"` |
| `webdav_url_env` | for WebDAV | environment variable containing the same parent WebDAV URL configured in Zotero; `/zotero` is appended when absent |
| `webdav_username_env` | for WebDAV | environment variable containing the WebDAV username |
| `webdav_password_env` | for WebDAV | environment variable containing the WebDAV password or app password |
| `webdav_auth` | no (default `"basic"`) | WebDAV authentication scheme: `"basic"` or `"digest"` |

```toml
[plugin.zotero]
api_key_env = "ZOTERO_API_KEY"
library_id = "1234567"
default_collection = "mem"
pdf_attachment_backend = "zotero"
```

To file the Zotero PDF copy through the same WebDAV account used by Zotero
desktop:

```toml
[plugin.zotero]
api_key_env = "ZOTERO_API_KEY"
library_id = "1234567"
default_collection = "mem"
pdf_attachment_backend = "webdav"
webdav_url_env = "ZOTERO_WEBDAV_URL"
webdav_username_env = "ZOTERO_WEBDAV_USERNAME"
webdav_password_env = "ZOTERO_WEBDAV_PASSWORD"
webdav_auth = "basic"
```

The three WebDAV settings name environment variables; credentials are never
stored in `config.toml`. WebDAV attachment syncing is supported by Zotero only
for personal libraries. Group-library attachments must use Zotero File Storage.

When Zotero rejects a filing job with a client error (`403` from an invalid or
read-only key, `404` from a library the key cannot see, `400` from a malformed
request), the job fails on its first attempt with the diagnostic preserved in
`mem jobs show <id>` — replaying it would only produce the same answer. Server
errors, rate limits, and network failures keep their normal retry-with-backoff,
and `mem jobs retry <id>` re-runs a job once the config is fixed.

Create the API key at [zotero.org/settings/keys](https://www.zotero.org/settings/keys)
with **library read/write** access (write access is required — this
plugin creates items, attachments, and collections, and files items into
them).

## What runs without any key

Most of this repo's test suite needs no Zotero credentials at all:

- **Mocked unit tests** (`tests/test_web_client.py`, `tests/test_local_client.py`,
  `tests/test_handler.py`, `tests/test_plugin.py`) drive every client method
  and the `paper.ingested` handler against an injected `httpx.MockTransport`
  — no network, no real Zotero calls.
- **Read-only live-local tests** (`tests/test_live_local.py`) talk to a
  *locally running Zotero 7 desktop app* over its local HTTP API
  (`127.0.0.1:23119`, no API key needed — it's the same machine's own
  library). They only ping and read; nothing is written. The whole module
  skips itself (with a clear reason) if Zotero desktop isn't open.

## What needs `ZOTERO_API_KEY`

`tests/test_live_web.py` runs live **write** tests against the real
`api.zotero.org` web API — creating and deleting items. It is hard-gated
behind two environment variables and skips itself (with a clear reason)
unless both are set:

```bash
export ZOTERO_API_KEY=...       # library read/write scope
export ZOTERO_LIBRARY_ID=...    # your numeric library id
uv run pytest tests/test_live_web.py -v
```

Everything these tests touch lives in a dedicated `mem-test` collection
(created via `ensure_collection("mem-test")` if it doesn't exist yet) with
item titles prefixed `[mem-test] `. The tests never read, modify, or
delete anything that predates the run; each item a test creates is
best-effort deleted (a real Zotero `DELETE`, using that item's current
version) in a `finally` block. The `mem-test` collection itself is left in
place for the next run.

## Live WebDAV connection test

`tests/test_live_webdav.py` is separately gated by
`ZOTERO_WEBDAV_URL`, `ZOTERO_WEBDAV_USERNAME`, and
`ZOTERO_WEBDAV_PASSWORD` (`ZOTERO_WEBDAV_AUTH` optionally selects
`basic` or `digest`). It allocates a random unused Zotero-style key,
uploads and reads back only that key's `.zip`/`.prop` pair, and deletes
and verifies removal of exactly that pair in `finally`. It never creates
or modifies a Zotero library item.

## Installing into a mem server

```bash
uv sync --package mem-zotero
```

then restart the mem server (plugin loading happens at startup; there is
no hot-reload). `mem plugin list` shows it as loaded once the restart
picks it up.
