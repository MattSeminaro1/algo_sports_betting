"""Clearing an identity conflict that has since been resolved.

A conflict is a snapshot of what was unknowable AT THE MOMENT it was recorded.
Nothing re-checked players, so a player conflict was permanent: the five
outstanding on 2026-09-19 (two Max Muncys, two Jose Fermins) had been bound
correctly and would still have been pushed every night forever.
"""

from __future__ import annotations

from shared import db, identity


def _conflict(source, source_key, league, name, kind="player"):
    with db.write_lock:
        db.connect().execute(
            "INSERT OR REPLACE INTO identity_conflicts"
            "(kind, source, source_key, name, league, team, candidates,"
            " seen, first_ts, last_ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (kind, source, source_key, name, league, "", "[]", 1, 0.0, 0.0))
        db.connect().commit()


def test_a_player_conflict_clears_once_an_alias_exists():
    # Bound by hand, the way a human resolves a genuine two-people-one-name
    # collision.
    with db.write_lock:
        db.connect().execute(
            "INSERT OR REPLACE INTO players VALUES(?,?,?,?,?,?)",
            ("mlb:test_twin#2", "Test Twin", "test twin", "MLB", "mlb:x", 0.0))
        db.connect().execute(
            "INSERT OR REPLACE INTO player_alias VALUES(?,?,?,?,?,?)",
            ("prizepicks", "MLB", "test twin@mlb:xyz", "mlb:test_twin#2",
             "Test Twin", 0.0))
        db.connect().commit()

    _conflict("prizepicks", "test twin@mlb:xyz", "MLB", "Test Twin")
    assert "test twin@mlb:xyz" in identity.prune_conflicts()


def test_an_unresolved_player_conflict_is_kept():
    # No alias: still genuinely unknown, and clearing it would be the guess
    # the conflict exists to refuse.
    _conflict("prizepicks", "nobody bound@mlb:zzz", "MLB", "Nobody Bound")
    identity.prune_conflicts()

    keys = {dict(r)["source_key"] for r in identity.conflicts()}
    assert "nobody bound@mlb:zzz" in keys


def test_pruning_is_scoped_to_the_source_that_was_resolved():
    # Two sources can hit the same collision independently. Clearing one must
    # not clear the other, whose alias may still be missing.
    with db.write_lock:
        db.connect().execute(
            "INSERT OR REPLACE INTO player_alias VALUES(?,?,?,?,?,?)",
            ("prizepicks", "MLB", "shared key@mlb:a", "mlb:test_twin#2",
             "Shared Key", 0.0))
        db.connect().commit()

    _conflict("prizepicks", "shared key@mlb:a", "MLB", "Shared Key")
    _conflict("parlayapi", "shared key@mlb:a", "MLB", "Shared Key")
    identity.prune_conflicts()

    left = {(dict(r)["source"], dict(r)["source_key"]) for r in identity.conflicts()}
    assert ("parlayapi", "shared key@mlb:a") in left, "cleared a source that was never bound"
    assert ("prizepicks", "shared key@mlb:a") not in left
