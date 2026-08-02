"""Authenticated core action for feeding normalized Notion webhook events."""
from mem.actions import ActionSpec
from mem.errors import MemError
from pydantic import BaseModel, Field


class NotionPageEvent(BaseModel):
    page_id: str = Field(min_length=1)
    deleted: bool = False


class IngestEventsInput(BaseModel):
    cursor: str = Field(min_length=1)
    events: list[NotionPageEvent]


def ingest_events(payload: IngestEventsInput, ctx) -> dict[str, object]:
    storage = ctx._service.storage
    if not hasattr(storage, "ingest_events"):
        raise MemError("notion.events.ingest requires the Notion storage backend")
    events = [event.model_dump() for event in payload.events]
    storage.ingest_events(events, cursor=payload.cursor)
    return {"accepted": len(events), "cursor": payload.cursor}


class NotionPlugin:
    name = "notion"

    def register(self, registry) -> None:
        registry.add_action(
            ActionSpec(
                name="notion.events.ingest",
                cli_path="notion events ingest",
                description="Record authenticated Notion page events for incremental sync.",
                input_model=IngestEventsInput,
                handler=ingest_events,
            )
        )


plugin = NotionPlugin()
