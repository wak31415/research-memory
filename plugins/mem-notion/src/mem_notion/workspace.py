"""Pure reconciliation planning for state-owned Notion resources and views."""
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from mem.errors import MemError

MANAGED_STATE_VERSION = 1


@dataclass(frozen=True)
class ManagedResource:
    key: str
    kind: Literal["page", "database", "view", "block"]
    version: int
    create_payload: Mapping[str, object]
    update_payload: Mapping[str, object]
    parent_id: str | None = None
    """Parent page for blocks, which are created by appending to their parent."""
    container: Mapping[str, object] | None = None
    """Title, icon, and description to apply to a view's container database."""
    container_key: str | None = None
    """When set, this view is an extra tab on the container that key created."""


@dataclass(frozen=True)
class ReconcileAction:
    operation: Literal["create", "update"]
    resource: ManagedResource
    resource_id: str | None

    @property
    def payload(self) -> Mapping[str, object]:
        return (
            self.resource.create_payload
            if self.operation == "create"
            else self.resource.update_payload
        )


def workspace_state(state: Mapping[str, Any]) -> Mapping[str, Any]:
    managed = state.get("workspace", {})
    version = managed.get("version", MANAGED_STATE_VERSION)
    if version > MANAGED_STATE_VERSION:
        raise MemError(f"unsupported managed workspace state version {version}")
    return managed


def plan_reconciliation(
    state: Mapping[str, Any], desired: list[ManagedResource]
) -> list[ReconcileAction]:
    """Plan creates/updates strictly from tracked IDs; titles are never adopted."""
    tracked = workspace_state(state).get("resources", {})
    actions = []
    for resource in desired:
        owner = tracked.get(resource.key)
        if owner is None:
            actions.append(ReconcileAction("create", resource, None))
            continue
        resource_id = owner.get("id")
        if not isinstance(resource_id, str) or not resource_id:
            raise MemError(f"managed resource '{resource.key}' has no state-owned ID")
        if owner.get("kind") != resource.kind:
            raise MemError(f"managed resource '{resource.key}' changed kind")
        if int(owner.get("version", 0)) < resource.version:
            actions.append(ReconcileAction("update", resource, resource_id))
    return actions


def record_reconciled(
    state: dict[str, Any], resource: ManagedResource, resource_id: str
) -> None:
    if not resource_id:
        raise MemError("managed resource ID cannot be empty")
    managed = state.setdefault(
        "workspace", {"version": MANAGED_STATE_VERSION, "resources": {}}
    )
    if managed.get("version", MANAGED_STATE_VERSION) > MANAGED_STATE_VERSION:
        raise MemError("cannot write newer managed workspace state")
    managed["version"] = MANAGED_STATE_VERSION
    managed.setdefault("resources", {})[resource.key] = {
        "id": resource_id,
        "kind": resource.kind,
        "version": resource.version,
    }
