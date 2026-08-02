import pytest
from mem.errors import MemError

from mem_notion.workspace import (
    ManagedResource,
    plan_reconciliation,
    record_reconciled,
)


def resource(version=1):
    return ManagedResource(
        key="homepage.running",
        kind="view",
        version=version,
        create_payload={"title": "Running now"},
        update_payload={"filter": {"Status": "running"}},
    )


def test_untracked_title_is_created_not_adopted():
    state = {"workspace": {"version": 1, "resources": {}}}
    action = plan_reconciliation(state, [resource()])[0]
    assert action.operation == "create"
    assert action.resource_id is None
    assert action.payload == {"title": "Running now"}


def test_only_state_owned_id_is_updated_for_newer_spec():
    state = {
        "workspace": {
            "version": 1,
            "resources": {
                "homepage.running": {"id": "view-123", "kind": "view", "version": 1}
            },
        }
    }
    action = plan_reconciliation(state, [resource(version=2)])[0]
    assert (action.operation, action.resource_id) == ("update", "view-123")
    assert action.payload == {"filter": {"Status": "running"}}


def test_current_resource_is_idempotent():
    state = {}
    item = resource()
    record_reconciled(state, item, "view-123")
    assert plan_reconciliation(state, [item]) == []


@pytest.mark.parametrize(
    "owner, message",
    [
        ({"kind": "view", "version": 0}, "state-owned ID"),
        ({"id": "page-1", "kind": "page", "version": 0}, "changed kind"),
    ],
)
def test_invalid_owned_resource_is_not_adopted_or_retyped(owner, message):
    state = {
        "workspace": {
            "version": 1,
            "resources": {"homepage.running": owner},
        }
    }
    with pytest.raises(MemError, match=message):
        plan_reconciliation(state, [resource()])


def test_newer_state_version_is_rejected():
    with pytest.raises(MemError, match="unsupported"):
        plan_reconciliation(
            {"workspace": {"version": 2, "resources": {}}}, [resource()]
        )
