"""Typer root app + ``mem`` console script (Typer instances are callable). A
callback resolves --url/--token/--timeout/--json into a CliState for subcommands."""
import json as _json
from collections.abc import Callable
from dataclasses import dataclass

import typer

from mem.cli import (action, admin, artifact_cmds, backend_cmds, edit_cmds,
                     plugin_cmds, schema_cmds, verbs)
from mem.cli.client import Settings, resolve_settings

app = typer.Typer(help="mem: portable semantic memory CLI.", no_args_is_help=True,
                  add_completion=False)

@dataclass
class CliState:
    settings: Settings
    json: bool

@app.callback()
def main(
    ctx: typer.Context,
    url: str | None = typer.Option(None, "--url", help="mem server URL."),
    token: str | None = typer.Option(None, "--token", help="Bearer token."),
    timeout: float | None = typer.Option(
        None, "--timeout", help="Seconds to wait for a response."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of text."),
) -> None:
    ctx.obj = CliState(
        settings=resolve_settings(url_flag=url, token_flag=token, timeout_flag=timeout),
        json=json_output,
    )

def out(ctx: typer.Context, data, human: Callable[[dict | list], str]) -> None:
    """Render data as JSON when --json was given, else via ``human``."""
    typer.echo(_json.dumps(data) if ctx.obj.json else human(data))

for _name in ("init", "serve", "status", "sync", "reindex"):
    app.command(_name)(getattr(admin, _name))
for _name, _fn in (("save", verbs.save), ("search", verbs.search),
                   ("list", verbs.list_), ("read", verbs.read),
                   ("edit", edit_cmds.edit), ("link", edit_cmds.link),
                   ("forget", edit_cmds.forget)):
    app.command(_name)(_fn)

category_app = typer.Typer(help="Category registry commands.")
category_app.command("list")(edit_cmds.category_list)
category_app.command("add")(edit_cmds.category_add)
app.add_typer(category_app, name="category")

project_app = typer.Typer(help="Project lifecycle commands.")
project_app.command("add")(verbs.project_add)
project_app.command("list")(verbs.project_list)
app.add_typer(project_app, name="project")

schema_app = typer.Typer(help="Reconcile portable and backend schemas.")
schema_app.command("diff")(schema_cmds.diff)
schema_app.command("apply")(schema_cmds.apply)
schema_app.command("import")(schema_cmds.import_)
schema_app.command("repair")(schema_cmds.repair)
schema_category_app = typer.Typer(help="Portable category declarations.")
schema_category_app.command("add")(edit_cmds.category_add)
schema_app.add_typer(schema_category_app, name="category")
schema_relation_app = typer.Typer(help="Portable relation declarations.")
schema_relation_app.command("add")(schema_cmds.relation_add)
schema_relation_app.command("list")(schema_cmds.relation_list)
schema_app.add_typer(schema_relation_app, name="relation")
app.add_typer(schema_app, name="schema")

notion_app = typer.Typer(help="Initialize Notion schema and dashboard-style views.")
notion_app.command("init")(schema_cmds.apply)
app.add_typer(notion_app, name="notion")

events_app = typer.Typer(help="Event log commands.")
events_app.command("list")(admin.events_list)
app.add_typer(events_app, name="events")

jobs_app = typer.Typer(help="Job queue commands.")
jobs_app.command("list")(admin.jobs_list)
jobs_app.command("show")(admin.jobs_show)
jobs_app.command("retry")(admin.jobs_retry)
app.add_typer(jobs_app, name="jobs")

action_app = typer.Typer(help="Plugin action commands.")
action_app.command("list")(action.action_list)
action_app.command("describe")(action.action_describe)
action_app.command("invoke")(action.action_invoke)
app.add_typer(action_app, name="action")

plugin_app = typer.Typer(help="Plugin install/list/update/remove commands.")
plugin_app.command("install")(plugin_cmds.plugin_install)
plugin_app.command("list")(plugin_cmds.plugin_list)
plugin_app.command("update")(plugin_cmds.plugin_update)
plugin_app.command("remove")(plugin_cmds.plugin_remove)
app.add_typer(plugin_app, name="plugin")

artifact_app = typer.Typer(help="Link research artifacts or include report images.")
artifact_app.command("link")(artifact_cmds.link)
artifact_app.command("include-image")(artifact_cmds.include_image)
app.add_typer(artifact_app, name="artifact")

backend_app = typer.Typer(help="Storage backend migration commands.")
backend_app.command("migrate")(backend_cmds.migrate)
backend_app.command("cleanup")(backend_cmds.cleanup)
app.add_typer(backend_app, name="backend")
