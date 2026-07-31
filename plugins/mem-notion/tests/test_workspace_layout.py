from mem_notion.workspace_layout import (
    HOME_BLOCKS,
    category_database_title,
    home_layout,
    layout_fingerprint,
    project_layout,
    tables_layout,
)

SOURCES = {
    "bug": "bugs",
    "experiment": "experiments",
    "hypothesis": "hypotheses",
    "paper": "papers",
    "problem": "problems",
    "project": "projects",
}


def test_home_opens_with_a_callout_and_ends_with_the_tables_footer():
    resources = home_layout("home", SOURCES)

    assert resources[0].key == "home.intro"
    assert resources[0].create_payload["type"] == "callout"
    assert [resource.key for resource in resources[-2:]] == [
        "home.divider",
        "home.footer",
    ]


def test_no_headings_or_captions_because_the_block_carries_its_own_label():
    resources = home_layout("home", SOURCES)
    frame = [r for r in resources if r.kind == "block"]

    # Notion cannot hide an inline database title, so a heading would duplicate it.
    assert {r.create_payload["type"] for r in frame} == {"callout", "divider", "paragraph"}
    needs_input = next(r for r in resources if r.key == "home.view.needs-input")
    assert needs_input.container["title"][0]["text"]["content"] == "Needs your decision"
    # Notion stores description on the shared data source, so a per-block
    # caption would overwrite every sibling container's.
    assert "description" not in needs_input.container


def test_the_decision_queue_comes_first_and_papers_last():
    assert [block.key for block in HOME_BLOCKS] == [
        "needs-input",
        "blockers",
        "experiments",
        "projects",
        "papers",
    ]


def test_related_views_become_tabs_on_one_container():
    resources = home_layout("home", SOURCES)
    experiments = [r for r in resources if r.key.startswith("home.view.experiments")]

    assert [r.key for r in experiments] == [
        "home.view.experiments",
        "home.view.experiments.landed",
        "home.view.experiments.inbox",
    ]
    # Only the first view creates the container; the rest attach to it.
    assert experiments[0].container_key is None
    assert "create_database" in experiments[0].create_payload
    for tab in experiments[1:]:
        assert tab.container_key == "home.view.experiments"
        assert "create_database" not in tab.create_payload
        assert tab.container is None
    # Tab names describe their own view; the block title lives on the container.
    assert [tab.create_payload["name"] for tab in experiments] == [
        "Running now",
        "Recently landed",
        "Inbox",
    ]
    assert experiments[0].container["title"][0]["text"]["content"] == "Experiments"


def test_no_home_view_shows_more_than_four_columns():
    views = [r for r in home_layout("home", SOURCES) if r.kind == "view"]

    assert views
    for view in views:
        visible = [
            item
            for item in view.create_payload["configuration"]["properties"]
            if item["visible"]
        ]
        assert 1 <= len(visible) <= 4
        assert visible[0]["property_id"] == "Title"


def test_blocks_are_skipped_when_their_category_is_not_provisioned():
    keys = {r.key for r in home_layout("home", {"experiment": "experiments"})}

    assert "home.view.needs-input" in keys
    assert "home.view.blockers" not in keys


def test_project_views_are_scoped_to_the_project_relation():
    resources = project_layout("vidmem", "project-page", SOURCES, status_property_id="s1")
    views = {r.key: r for r in resources}

    needs_input = views["project.vidmem.view.needs-input"].create_payload["filter"]
    assert needs_input["and"][0]["relation"]["contains"] == "project-page"
    assert needs_input["and"][1]["select"]["equals"] == "need-input"
    current = views["project.vidmem.view.experiments"].create_payload
    assert current["type"] == "table"
    assert current["configuration"]["group_by"]["property_id"] == "s1"


def test_the_grouped_view_is_dropped_when_the_status_property_is_unknown():
    keys = {
        r.key
        for r in project_layout("vidmem", "page", SOURCES, status_property_id="")
    }

    # Results still ships as the block's own container, just without the group.
    assert "project.vidmem.view.experiments.results" not in keys
    assert "project.vidmem.view.experiments" in keys


def test_tables_page_gets_only_an_intro_since_tables_describe_themselves():
    resources = tables_layout("data-page", sorted(SOURCES))

    assert [resource.key for resource in resources] == ["tables.intro"]
    assert all(resource.parent_id == "data-page" for resource in resources)


def test_category_tables_get_human_titles_icons_and_descriptions():
    titled = category_database_title("experiment")

    assert titled["title"] == [{"type": "text", "text": {"content": "Experiments"}}]
    assert titled["icon"] == {"type": "emoji", "emoji": "🧪"}
    assert titled["description"][0]["text"]["content"].startswith("Runs, sweeps")


def test_the_fingerprint_only_moves_when_the_layout_moves():
    baseline = layout_fingerprint(home_layout("home", SOURCES))

    assert baseline == layout_fingerprint(home_layout("home", SOURCES))
    assert baseline != layout_fingerprint(home_layout("other-home", SOURCES))
    assert baseline != layout_fingerprint(home_layout("home", {"experiment": "e"}))
