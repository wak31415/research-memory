# mem-paper

`mem-paper` is a local `mem` plugin that ingests PDFs as canonical paper
entities and stores source/conversion outputs through mem's configured
`ArtifactStore`.

## Workflow

- Python ≥3.12; use `uv`.
- Practice TDD and keep tests with implementation.
- Marker runs only in an isolated subprocess.
- Never log credentials, source PDF bytes, or model output unnecessarily.
- Keep commits below 200 changed code lines, excluding lockfiles and Markdown.
- Do not publish or push without explicit authorization.
