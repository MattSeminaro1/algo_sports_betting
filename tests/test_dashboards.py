"""The Grafana dashboards, checked as code.

A panel with a broken query does not raise anything -- it renders a small red
box on a page nobody is looking at, and the dashboard still reads as healthy
because twelve other panels drew fine. So the JSON is validated here, and
where the real archive is present every query is actually run against it.
"""

import json
import pathlib
import re
import sqlite3

import pytest

DASH = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "grafana"
DASHBOARDS = sorted((DASH / "dashboards").glob("*.json"))
ARCHIVE = pathlib.Path(__file__).resolve().parents[1] / "data" / "board.db"

# The uid the provisioned datasource declares. Every panel must name it: a
# panel pointing at a datasource that does not exist renders empty rather than
# failing, which is the worst of both.
DS_UID = "algo-sqlite"


def load(p):
    return json.loads(p.read_text(encoding="utf-8"))


def targets(dash):
    for panel in dash["panels"]:
        for t in panel.get("targets", []):
            yield panel, t


def test_there_are_dashboards_to_check():
    assert DASHBOARDS, "deploy/grafana/dashboards is empty"


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_dashboard_is_wellformed(path):
    d = load(path)
    assert d["uid"] and d["title"] and d["panels"]
    ids = [p["id"] for p in d["panels"]]
    assert len(ids) == len(set(ids)), f"duplicate panel ids in {path.name}"
    for p in d["panels"]:
        assert p.get("description"), f"{p['title']} has no description"
        g = p["gridPos"]
        assert 0 <= g["x"] and g["x"] + g["w"] <= 24, \
            f"{p['title']} runs off the 24-column grid"


def test_dashboard_uids_are_unique():
    """Two dashboards sharing a uid means provisioning silently keeps one."""
    uids = [load(p)["uid"] for p in DASHBOARDS]
    assert len(uids) == len(set(uids))


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_every_panel_points_at_the_provisioned_datasource(path):
    for panel in load(path)["panels"]:
        # A `row` is a section header, not a query. It has no datasource
        # because it has nothing to fetch -- demanding one would force a
        # meaningless field onto every divider.
        if panel.get("type") == "row":
            assert "targets" not in panel or not panel["targets"], (
                f"{panel['title']} is a row but carries a query")
            continue
        assert panel["datasource"]["uid"] == DS_UID, panel["title"]


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_query_text_is_not_stale(path):
    """Grafana keeps two copies of the SQL and runs `rawQueryText`.

    Editing one and not the other leaves a panel running a query that is not
    the one written in the file, which is a genuinely horrible thing to debug.
    """
    for panel, t in targets(load(path)):
        assert t["rawQueryText"] == t["queryText"], panel["title"]


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_a_time_series_panel_declares_its_time_column(path):
    for panel, t in targets(load(path)):
        if t["queryType"] == "time series":
            assert t["timeColumns"], panel["title"]
            for col in t["timeColumns"]:
                assert re.search(rf"\bAS {col}\b", t["rawQueryText"]), \
                    f"{panel['title']} declares '{col}' but never selects it"


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_no_panel_writes(path):
    """The archive is the one asset here that money cannot recreate."""
    forbidden = ("insert", "update", "delete", "drop", "alter", "create",
                 "attach", "pragma", "replace into")
    for panel, t in targets(load(path)):
        low = t["rawQueryText"].lower()
        for word in forbidden:
            assert not re.search(rf"\b{word}\b", low), \
                f"{panel['title']} contains '{word}'"


@pytest.mark.skipif(not ARCHIVE.exists(), reason="no local archive to query")
@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.stem)
def test_every_panel_query_runs_against_the_archive(path):
    """The check that matters: does the SQL work on the real schema.

    Read-only, and it asserts nothing about the VALUES -- a dashboard that
    only passes when the numbers look good is a dashboard that breaks on a
    quiet day.
    """
    con = sqlite3.connect(f"file:{ARCHIVE}?mode=ro", uri=True)
    try:
        for panel, t in targets(load(path)):
            sql = t["rawQueryText"]
            # Grafana substitutes the time picker before the query is sent.
            sql = sql.replace("$__from", "0").replace("$__to", "9" * 14)
            try:
                con.execute(sql).fetchall()
            except sqlite3.Error as e:
                pytest.fail(f"{path.name} / {panel['title']}: {e}\n{sql}")
    finally:
        con.close()


def test_the_datasource_file_matches_what_the_panels_expect():
    text = (DASH / "provisioning" / "datasources"
            / "sqlite.yaml").read_text(encoding="utf-8")
    assert f"uid: {DS_UID}" in text
    assert "frser-sqlite-datasource" in text
    # Grafana has no business writing to the archive.
    assert "editable: false" in text
