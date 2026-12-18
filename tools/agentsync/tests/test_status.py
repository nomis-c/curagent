from agentsync.status import Status, parse_block, render_block, splice_body, FileEntry


def _status(**kwargs) -> Status:
    data = dict(
        login="bob",
        role="B",
        goal="Europe PMC search with retries and disk cache",
        state="active",
        heartbeat="2026-12-18T13:04:00Z",
        files=[
            FileEntry(path="curagent/http.py", status="touched", ranges=[[40, 88]]),
            FileEntry(path="curagent/literature.py", status="planned", ranges=[]),
        ],
    )
    data.update(kwargs)
    return Status(**data)


def test_render_parse_round_trip():
    block = render_block(_status())
    parsed = parse_block(block)
    assert parsed is not None
    assert parsed.login == "bob"
    assert parsed.role == "B"
    assert parsed.goal.startswith("Europe PMC")
    assert parsed.files[0].path == "curagent/http.py"
    assert parsed.files[0].ranges == [[40, 88]]
    assert parsed.files[1].status == "planned"


def test_splice_keeps_human_text():
    human_before = "Please review the retry logic.\n\n"
    human_after = "\n\nNotes from the author stay here.\n"
    original = human_before + render_block(_status(goal="old goal")) + human_after
    updated = splice_body(original, render_block(_status(goal="new goal")))
    assert updated.startswith(human_before)
    assert updated.endswith(human_after)
    assert "new goal" in updated
    assert "old goal" not in updated
    # Byte-for-byte outside the markers.
    start = original.index("<!-- agentsync:begin -->")
    stop = original.index("<!-- agentsync:end -->") + len("<!-- agentsync:end -->")
    new_start = updated.index("<!-- agentsync:begin -->")
    new_stop = updated.index("<!-- agentsync:end -->") + len("<!-- agentsync:end -->")
    assert original[:start] == updated[:new_start]
    assert original[stop:] == updated[new_stop:]


def test_missing_markers_puts_block_in_front():
    body = splice_body("Human description.\n", render_block(_status()))
    assert body.startswith("<!-- agentsync:begin -->")
    assert body.endswith("Human description.\n")
    assert "\n\nHuman description.\n" in body


def test_goal_cannot_break_out_of_comment():
    block = render_block(_status(goal='close --> <script>alert(1)</script>'))
    assert "-->" not in block.split("<!-- agentsync:data ", 1)[1].split(" -->", 1)[0]
    assert "<script>" not in block
    parsed = parse_block(block)
    assert parsed is not None
    assert "script" in parsed.goal
