"""`--events` must see BOTH archive basenames, not just `events.jsonl`.

THE BUG THIS GUARDS. run/query.py globbed `events.jsonl*` only. That is
run/ingest's basename; phx/board_live writes `matched.jsonl`, and it is the
busiest writer in the repo. So `--events` could not see the board_live archive
at all -- and once run/stream.py retired on 2026-09-15 and nothing wrote
`events.jsonl` any more, `--events` failed outright with DuckDB's "No files
found", for every query, including ones that never mentioned events.

The identical basename assumption had already cost four days in
shared/eventlog.py's freshness checks, where it reported a dead archive
sitting beside a busy one. Hence shared.eventlog.ARCHIVE_STEMS: one list, so
a third reader cannot enumerate it wrong a third time.
"""

from __future__ import annotations

from shared import eventlog


def test_both_archive_basenames_are_declared():
    assert set(eventlog.ARCHIVE_STEMS) == {"events", "matched"}


def test_query_globs_are_built_from_the_shared_list():
    """Not a hand-copied tuple that can drift from the freshness checks."""
    from run import query

    assert set(query.EVENT_GLOBS) == set(eventlog.ARCHIVE_STEMS)
    for stem, pattern in query.EVENT_GLOBS.items():
        assert pattern.endswith(f"{stem}.jsonl*"), (
            f"{stem} glob would not match its own gzipped partitions")


def test_the_freshness_alias_still_points_at_the_same_list():
    """_FRESHNESS_STEMS is the historical name and is still referenced."""
    assert eventlog._FRESHNESS_STEMS is eventlog.ARCHIVE_STEMS


def test_matched_is_reachable_and_is_its_own_view(tmp_path):
    """Two views, not one union: an events row wraps its tick in `payload`,
    a matched row is flat. Unioned, every column of each is NULL on the
    other's rows and `SELECT *` describes neither."""
    from run import query

    assert "matched" in query.EVENT_GLOBS
    assert "events" in query.EVENT_GLOBS
    assert query.EVENT_GLOBS["matched"] != query.EVENT_GLOBS["events"]
