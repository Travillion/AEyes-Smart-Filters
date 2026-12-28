import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from aeyes.analysis.artifacts import (
    FrameObservation,
    MovieIdentity,
    ObservationStatus,
    ProcessingMetadata,
    WindowArtifact,
    write_window_artifact,
)
from aeyes.analysis.movie_run_manifest import (
    create_movie_run_manifest,
    finish_movie_run_manifest,
    mark_movie_window_completed,
)
from aeyes.analysis.review import load_review_decisions, load_review_session
from aeyes.analysis.review_server import _group_items, create_review_server
from aeyes.video.timestamps import TimeRange


def _session(tmp_path, *, more_findings=False):
    run = tmp_path / "run"
    run.mkdir()
    movie = MovieIdentity(
        source_path="E:/Movies/Test.mkv",
        duration_seconds=Decimal(10),
    )
    processing = ProcessingMetadata(
        stage="pass1",
        created_at="2026-12-05T12:00:00Z",
        model_id="test-model",
        prompt_version="test",
        response_schema_version="test",
        sampling={"sample_rate": 6},
        preprocessing_version="test",
        algorithm_version="test",
    )
    manifest = create_movie_run_manifest(
        run / "run-manifest.json",
        run_id="review-server-test",
        movie=movie,
        processing=processing,
        analysis_range=TimeRange(Decimal(0), Decimal(10)),
        expected_windows=[(Decimal(0), Decimal(10))],
        configuration={},
    )
    observation = FrameObservation(
        observation_id="obs-one",
        timestamp=Decimal("2.5"),
        pts=25,
        time_base_numerator=1,
        time_base_denominator=10,
        status=ObservationStatus.SUSPICIOUS,
        reason="Possible finding in test frame.",
        source_window_index=0,
        source_frame_index=25,
        request_round=0,
        model_id="test-model",
        category="nudity",
    )
    observations = (observation,)
    if more_findings:
        observations += (
            replace(
                observation,
                observation_id="obs-two",
                timestamp=Decimal("2.6"),
                pts=26,
                source_frame_index=26,
            ),
            replace(
                observation,
                observation_id="obs-three",
                timestamp=Decimal("2.7"),
                pts=27,
                source_frame_index=27,
            ),
        )
    artifact = WindowArtifact(
        run_id="review-server-test",
        movie=movie,
        window_index=0,
        start_seconds=Decimal(0),
        end_seconds=Decimal(10),
        processing=processing,
        interactions=(),
        observations=observations,
    )
    artifact_path = write_window_artifact(run, artifact)
    mark_movie_window_completed(manifest, window_index=0, artifact_path=artifact_path)
    finish_movie_run_manifest(manifest, status="completed")
    return load_review_session(run)


def _request(server, path, *, method="GET", token=None, body=None):
    headers = {}
    if token is not None:
        headers["X-AEyes-Token"] = token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_review_server_requires_token(tmp_path):
    server = create_review_server(_session(tmp_path), token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _request(server, "/api/session")
        assert status == 403
        status, body = _request(server, "/api/session", token="test-secret")
        assert status == 200
        payload = json.loads(body)
        assert payload["items"][0]["id"] == "obs-one"
        assert payload["groups"] == [
            {
                "id": "obs-one",
                "category": "nudity",
                "start_timestamp": "2.5",
                "end_timestamp": "2.5",
                "item_ids": ["obs-one"],
                "item_count": 1,
            }
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_review_server_saves_and_clears_decisions(tmp_path):
    session = _session(tmp_path)
    server = create_review_server(session, token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = _request(
            server,
            "/api/decisions/obs-one",
            method="PUT",
            token="test-secret",
            body={
                "outcome": "keep",
                "note": "Verified by reviewer.",
                "corrected_category": "gore",
            },
        )
        assert status == 200
        assert json.loads(body)["decision"]["corrected_category"] == "gore"
        assert load_review_decisions(session)["obs-one"].outcome.value == "keep"

        status, body = _request(
            server, "/api/decisions/obs-one", method="DELETE", token="test-secret"
        )
        assert status == 200
        assert json.loads(body)["cleared"] is True
        assert load_review_decisions(session) == {}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_review_server_exposes_snapshot_rebuild_action(tmp_path, monkeypatch):
    import aeyes.analysis.review_server as server_module

    server = create_review_server(_session(tmp_path), token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        server_module,
        "rebuild_review_evidence",
        lambda session, observation_id: Path("restored.png"),
    )
    try:
        status, body = _request(
            server,
            "/api/evidence/obs-one/rebuild",
            method="POST",
            token="test-secret",
        )
        assert status == 200
        assert json.loads(body)["rebuilt"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_review_server_rejects_invalid_category_and_unknown_observation(tmp_path):
    server = create_review_server(_session(tmp_path), token="test-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, _ = _request(
            server,
            "/api/decisions/obs-one",
            method="PUT",
            token="test-secret",
            body={"outcome": "keep", "corrected_category": "not-a-category"},
        )
        assert status == 400
        status, _ = _request(
            server,
            "/api/decisions/not-real",
            method="PUT",
            token="test-secret",
            body={"outcome": "keep"},
        )
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_review_groups_adjacent_categories_and_rejected_boundaries():
    def item(identifier, timestamp, category, outcome=None):
        return {
            "id": identifier,
            "timestamp": str(timestamp),
            "category": category,
            "decision": {"outcome": outcome} if outcome else None,
        }

    items = [
        item("n1", "1.0", "nudity"),
        item("n2", "2.0", "nudity"),
        item("g1", "3.0", "gore"),
        item("n3", "4.0", "nudity"),
        item("n-rejected", "5.0", "nudity", "reject"),
        item("n4", "6.0", "nudity"),
        item("n5", "7.0", "nudity"),
        item("g2", "8.0", "gore"),
    ]

    groups = _group_items(items)

    assert [group["item_ids"] for group in groups] == [
        ["n1", "n2"],
        ["g1"],
        ["n3"],
        ["n4", "n5"],
        ["g2"],
    ]
    assert [group["category"] for group in groups] == [
        "nudity",
        "gore",
        "nudity",
        "nudity",
        "gore",
    ]
    assert [group["item_count"] for group in groups] == [2, 1, 1, 2, 1]
    assert all("n-rejected" not in group["item_ids"] for group in groups)


def test_review_groups_split_on_missing_analyzed_target_frames():
    items = [
        {
            "id": "n1",
            "timestamp": "1.0",
            "category": "nudity",
            "frame_sequence_index": 10,
            "window_index": 0,
            "decision": None,
        },
        {
            "id": "n2",
            "timestamp": "1.5",
            "category": "nudity",
            "frame_sequence_index": 11,
            "window_index": 0,
            "decision": None,
        },
        {
            "id": "n3",
            "timestamp": "2.5",
            "category": "nudity",
            "frame_sequence_index": 13,
            "window_index": 0,
            "decision": None,
        },
        {
            "id": "n4",
            "timestamp": "3.0",
            "category": "nudity",
            "frame_sequence_index": 14,
            "window_index": 0,
            "decision": None,
        },
        {
            "id": "n5",
            "timestamp": "3.5",
            "category": "nudity",
            "frame_sequence_index": 15,
            "window_index": 2,
            "decision": None,
        },
    ]

    groups = _group_items(items)

    assert [group["item_ids"] for group in groups] == [
        ["n1", "n2"],
        ["n3", "n4"],
        ["n5"],
    ]


def test_review_grouping_keeps_duplicate_overlap_frame_together():
    items = [
        {
            "id": "first-window",
            "timestamp": "2.0",
            "category": "nudity",
            "frame_sequence_index": 20,
            "window_index": 0,
            "decision": None,
        },
        {
            "id": "overlap-window",
            "timestamp": "2.0",
            "category": "nudity",
            "frame_sequence_index": 20,
            "window_index": 1,
            "decision": None,
        },
    ]

    groups = _group_items(items)

    assert len(groups) == 1
    assert groups[0]["item_ids"] == ["first-window", "overlap-window"]


def test_review_html_exposes_frame_navigation_and_scrollable_overview():
    from aeyes.analysis.review_server import _html

    page = _html("test-secret").decode("utf-8")

    assert "Previous frame" in page
    assert "Next frame" in page
    assert "overflow-y:auto" in page
    assert "scrollTarget={overview,row:selectedRow,heading}" in page
    assert page.count("let scrollTarget=null;") == 1
    assert "host.replaceChildren(root);if(scrollTarget)scrollFrameRowToTop" in page
    assert page.index(
        "host.replaceChildren(root);if(scrollTarget)scrollFrameRowToTop"
    ) > page.index("let scrollTarget=null")
    assert "container.scrollTop+=rowRect.top-containerRect.top-headingHeight" in page
    assert "scrollIntoView(" not in page
    assert "scroll-behavior:smooth" not in page


def test_review_grouping_preserves_input_order_for_equal_timestamps():
    items = [
        {"id": "first", "timestamp": "2.0", "category": "nudity", "decision": None},
        {"id": "second", "timestamp": "2.0", "category": "gore", "decision": None},
        {"id": "third", "timestamp": "2.0", "category": "nudity", "decision": None},
    ]

    groups = _group_items(items)

    assert [group["item_ids"] for group in groups] == [
        ["first"],
        ["second"],
        ["third"],
    ]


def test_review_page_exposes_group_evidence_controls():
    from aeyes.analysis.review_server import _html

    page = _html("test-token").decode("utf-8")
    assert "Build missing" in page
    assert "Delete snapshots" in page
    assert "Show snapshots" in page
    assert "Hide snapshots" in page
    assert "/api/evidence/group/build" in page
    assert "/api/evidence/group/delete" in page


def test_pass1_review_keyboard_shortcuts(tmp_path, review_browser):
    browser, expect = review_browser
    session = _session(tmp_path, more_findings=True)
    with create_review_server(session, token="test-secret") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page = browser.new_page()
            mutations = []
            page.on(
                "request",
                lambda request: mutations.append(request) if request.method != "GET" else None,
            )
            page.goto(f"http://127.0.0.1:{server.server_port}/?token=test-secret")
            active = page.locator("#detail .sub").first
            expect(active).to_contain_text("obs-one")
            note = page.locator("#note")
            note.press("f")
            note.press("c")
            note.press("r")
            note.press("v")
            expect(note).to_have_value("fcrv")
            editable = page.locator("#editable")
            page.evaluate("""() => {
              const input = document.createElement('div');
              input.id = 'editable';
              input.contentEditable = 'true';
              document.body.append(input);
            }""")
            editable.press("f")
            expect(editable).to_have_text("f")
            page.get_by_role("button", name="Flag finding").focus()
            page.keyboard.press("Control+Alt+f")
            page.keyboard.press("Shift+c")
            expect(active).to_contain_text("obs-one")
            assert not mutations

            snapshot = page.locator(".evidence")
            page.keyboard.press("v")
            expect(snapshot).to_be_hidden()
            expect(note).to_have_value("fcrv")
            page.keyboard.press("v")
            expect(snapshot).to_be_visible()
            assert not mutations

            page.keyboard.down("f")
            expect(active).to_contain_text("obs-two")
            page.keyboard.down("f")
            expect(active).to_contain_text("obs-two")
            page.keyboard.up("f")
            page.keyboard.press("c")
            expect(active).to_contain_text("obs-three")
            assert [(request.method, request.url.rsplit("/", 1)[-1]) for request in mutations] == [
                ("PUT", "obs-one"),
                ("PUT", "obs-two"),
            ]

            page.locator("#filter").select_option("reject")
            expect(active).to_contain_text("obs-two")
            page.get_by_role("button", name="Reset review").focus()
            page.keyboard.press("r")
            expect(page.get_by_text("No observations match these filters.")).to_be_visible()
        finally:
            server.shutdown()
            thread.join(timeout=5)

    reopened = load_review_session(session.run_directory)
    decisions = load_review_decisions(reopened)
    assert set(decisions) == {"obs-one"}
    assert decisions["obs-one"].outcome.value == "keep"
    assert decisions["obs-one"].note == "fcrv"
    assert [item.observation for item in reopened.items] == [
        item.observation for item in session.items
    ]
