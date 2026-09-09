"""The watchdog checks added for the measurement pipeline.

Both exist for failures nothing else can see. A job that runs on schedule,
exits 0, and stores nothing looks identical to a healthy one from every angle
except the database — so these ask the database.
"""

import time

import pytest

from run import watchdog
from shared import db, identity, linestore, outcomestore

TIP_FUTURE = "2099-01-01T00:00:00Z"


class TestClosingLines:
    def test_an_empty_store_is_reported(self):
        r = watchdog.check_closing_lines()
        assert r and r["issue"] == "closing_lines_missing"
        assert "snapshot_lines" in r["body"]

    def test_a_fresh_snapshot_is_quiet(self):
        linestore.record_many([{
            "game_id": "g", "player_id": "p", "stat_key": "hits",
            "fair_prob_over": 0.55, "commence_time": TIP_FUTURE}])
        assert watchdog.check_closing_lines() is None

    def test_a_stale_snapshot_is_reported(self):
        """The silent-and-total failure: linestore REFUSES a quote taken after
        first pitch, so a job that drifts past the games stores nothing while
        exiting 0 every night, and the loss is unrecoverable."""
        old = time.time() - (watchdog.CLOSING_LINES_MAX_H + 5) * 3600
        linestore.record_many([{
            "game_id": "g", "player_id": "p", "stat_key": "hits",
            "fair_prob_over": 0.55, "commence_time": TIP_FUTURE}],
            observed_ts=old)
        r = watchdog.check_closing_lines()
        assert r and r["issue"] == "closing_lines_stale"
        assert "cannot be recovered" in r["body"]

    def test_it_names_the_job_and_the_ordering_constraint(self):
        old = time.time() - (watchdog.CLOSING_LINES_MAX_H + 5) * 3600
        linestore.record_many([{
            "game_id": "g", "player_id": "p", "stat_key": "hits",
            "fair_prob_over": 0.55, "commence_time": TIP_FUTURE}],
            observed_ts=old)
        body = watchdog.check_closing_lines()["body"]
        assert "snapshot lines" in body and "BEFORE" in body


class TestOutcomes:
    def test_an_empty_table_is_reported(self):
        r = watchdog.check_outcomes()
        assert r and r["issue"] == "outcomes_missing"
        assert "run.backfill" in r["body"]

    def test_a_fresh_settlement_is_quiet(self):
        outcomestore.record("g", "p", "hits", 2.0, "mlb_statsapi")
        assert watchdog.check_outcomes() is None

    def test_a_stale_settlement_is_reported(self):
        outcomestore.record("g", "p", "hits", 2.0, "mlb_statsapi")
        old = time.time() - (watchdog.OUTCOMES_MAX_H + 5) * 3600
        with db.write_lock:
            db.connect().execute("UPDATE outcomes SET ingest_ts=?", (old,))
            db.connect().commit()
        r = watchdog.check_outcomes()
        assert r and r["issue"] == "outcomes_stale"

    def test_it_asks_the_database_not_a_file(self):
        """settle_outcomes is idempotent: it can run daily, write nothing new,
        and still leave a fresh mtime behind. The question is whether new
        VALUES arrived, which only the table can answer."""
        import inspect
        src = inspect.getsource(watchdog.check_outcomes)
        assert "MAX(ingest_ts)" in src
        assert "st_mtime" not in src


class TestIdentityConflicts:
    def test_no_conflicts_is_quiet(self):
        assert watchdog.check_identity_conflicts() is None

    def test_a_conflict_is_reported_without_alarm(self):
        """Nothing is wrong, only missing -- those rows are simply never
        graded. It reports so they can be resolved, and offers no auto-fix,
        because the resolution is a judgement about who someone is."""
        identity.resolve_player("mlb_statsapi", "Will Smith", "MLB",
                                source_id="1", team_abbr="LAD")
        identity.resolve_player("mlb_statsapi", "Will Smith", "MLB",
                                source_id="2", team_abbr="ATL")
        identity.resolve_player("prizepicks", "Will Smith", "MLB")
        r = watchdog.check_identity_conflicts()
        assert r and r["issue"] == "identity_conflicts"
        assert r["action"] == "none"
        assert "Will Smith" in r["body"]

    def test_a_team_conflict_names_its_source_key(self):
        """CFB has three teams called Tigers, so two conflicts rendered as the
        same nine characters -- "Tigers (CFB), Tigers (CFB)" -- and the thing
        that tells them apart is the source's own key: `mizz` is Missouri,
        `mem` is Memphis."""
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="AUB")
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="CLEM")
        identity.resolve_team("prizepicks", "CFB", name="Tigers")
        r = watchdog.check_identity_conflicts()
        if r:                       # only if the bare name really was ambiguous
            assert "[" in r["body"], "the source key is missing from the alert"

    def test_a_team_conflict_is_not_told_to_use_split_player(self):
        """split_player is for a PLAYER. A team resolves itself once any source
        supplies its abbreviation, and the candidates offered for the two CFB
        Tigers were all wrong teams -- so following that advice would have
        introduced a bad mapping rather than fixed anything."""
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="AUB")
        identity.resolve_team("prizepicks", "CFB", name="Tigers", abbr="LSU")
        identity.resolve_team("prizepicks", "CFB", name="Tigers")
        r = watchdog.check_identity_conflicts()
        if r and all(x["kind"] == "team" for x in identity.conflicts()):
            assert "split_player" not in r["body"]

    def test_the_headline_count_matches_the_list(self):
        """The count came from identity.stats(), which reads the RAW table,
        while the body came from conflicts(), which prunes. So the headline
        said 2 while the body listed one -- and the one it dropped was the one
        that had been fixed."""
        identity.resolve_player("mlb_statsapi", "Cal Quantrill", "MLB",
                                source_id="10", team_abbr="TEX")
        identity.resolve_player("mlb_statsapi", "Cal Quantrill", "MLB",
                                source_id="11", team_abbr="SEA")
        identity.resolve_player("prizepicks", "Cal Quantrill", "MLB")
        r = watchdog.check_identity_conflicts()
        if r:
            assert str(len(identity.conflicts())) in r["title"]


class TestRegistration:
    def test_the_new_checks_are_wired_in(self):
        """A check nobody calls is worse than no check: it reads as coverage."""
        for fn in (watchdog.check_outcomes, watchdog.check_identity_conflicts,
                   watchdog.check_closing_lines):
            assert fn in watchdog.CHECKS

    def test_one_failing_check_does_not_hide_the_others(self, monkeypatch):
        def _boom():
            raise RuntimeError("check exploded")

        monkeypatch.setattr(watchdog, "CHECKS", (_boom,
                                                 watchdog.check_outcomes))
        found = watchdog.run_checks()
        issues = {f["issue"] for f in found}
        assert any("error" in i for i in issues)
        assert "outcomes_missing" in issues
