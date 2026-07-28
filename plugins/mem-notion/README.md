# mem-notion

Pluggable Notion canonical-content and artifact providers for
[mem](../..), using Notion API version `2026-03-11`.

The plugin is local and unpublished. Install with `uv sync`.

Live tests require `NOTION_API_TOKEN` and `NOTION_PARENT_PAGE_ID` in `.env`, and
must be opted into with `MEM_NOTION_LIVE=1`. Secrets are loaded without being logged.

Canonical mem frontmatter is stored in managed Notion properties and is
reconstructed when pages are read; it is not shown in page content. The useful
properties are Title, Authors, Project, Created, Tags, and Status. Internal
round-trip properties such as Mem ID, Updated, Writer, Source, Revision,
Artifact Files, and Mem Manifest remain schema-managed.

The provisioned default table view automatically hides Mem ID, Mem Manifest,
Revision, and Writer. The fields remain schema-managed for synchronization and
can still be shown manually in Notion. Visibility in additional user-created
views remains under the user's control.

Paper pages show the digest first. Marker full text is collapsed by default and
can be expanded or omitted with `[plugin.paper.page] full_text`. Figures are
real image blocks in a collapsed Figures section, while the source PDF, Marker
Markdown, block sidecar, and figure artifacts remain attached and indexed.
