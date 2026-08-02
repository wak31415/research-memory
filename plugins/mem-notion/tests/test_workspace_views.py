from mem_notion.workspace_views import (
    COLUMN_WIDTH,
    TITLE_WIDTH,
    linked_view,
    page_resources,
    status_group_by,
    view_properties,
)


def test_the_only_managed_child_page_is_the_low_prominence_tables_page():
    pages = page_resources("home")

    assert [resource.key for resource in pages] == ["page.data"]
    assert pages[0].create_payload["icon"] == {"type": "emoji", "emoji": "🗄"}
    assert pages[0].update_payload["properties"]["title"]["title"][0]["text"] == {
        "content": "Raw tables"
    }


def test_table_columns_are_sized_and_dates_are_relative():
    properties = view_properties(("Title", "Projects", "Updated"), table=True)

    assert [item["width"] for item in properties] == [
        TITLE_WIDTH,
        COLUMN_WIDTH,
        COLUMN_WIDTH,
    ]
    assert properties[2]["date_format"] == "relative"
    assert properties[2]["time_format"] == "hidden"
    assert all(item["visible"] for item in properties)
    assert "width" not in view_properties(("Title",), table=False)[0]


def test_a_table_view_labels_its_container_and_carries_header_defaults():
    view = linked_view(
        key="home.view.needs-input",
        name="Needs your decision",
        icon="⚡",
        source_id="src",
        parent_page_id="home",
        properties=("Title", "Updated"),
        filter_={"property": "Status", "select": {"equals": "need-input"}},
    )

    configuration = view.create_payload["configuration"]
    assert configuration["type"] == "table"
    assert configuration["wrap_cells"] is True
    assert configuration["frozen_column_index"] == 1
    assert configuration["show_vertical_lines"] is False
    # A blank container makes Notion fall back to showing the source name, and
    # the title cannot be hidden, so it is the block's only label.
    assert view.container == {
        "title": [{"type": "text", "text": {"content": "Needs your decision"}}],
        "icon": {"type": "emoji", "emoji": "⚡"},
    }
    assert view.create_payload["create_database"]["parent"]["page_id"] == "home"
    assert "position" not in view.create_payload["create_database"]


def test_a_tab_view_attaches_to_an_existing_container_instead_of_creating_one():
    tab = linked_view(
        key="home.view.experiments.inbox",
        name="Inbox",
        source_id="src",
        properties=("Title",),
        container_key="home.view.experiments",
    )

    assert tab.container_key == "home.view.experiments"
    assert tab.container is None
    assert "create_database" not in tab.create_payload


def test_a_grouped_table_gives_group_headers_and_column_headers():
    view = linked_view(
        key="project.p.view.current-work",
        name="Experiments · in progress",
        icon="🧪",
        source_id="src",
        parent_page_id="project",
        properties=("Title",),
        group_by=status_group_by("status-id"),
    )

    assert view.create_payload["configuration"]["group_by"] == {
        "type": "select",
        "property_id": "status-id",
        "sort": {"type": "manual"},
        "hide_empty_groups": True,
    }


def test_a_gallery_view_shows_compact_cards():
    view = linked_view(
        key="home.view.projects",
        name="Projects · active",
        icon="🗂",
        source_id="src",
        parent_page_id="home",
        properties=("Title", "Status"),
        kind="gallery",
    )

    configuration = view.create_payload["configuration"]
    assert view.create_payload["type"] == "gallery"
    assert configuration["card_layout"] == "compact"
    assert configuration["cover"] == {"type": "page_content"}
