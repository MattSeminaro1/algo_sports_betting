"""A process nothing supervises can stall the whole system while every check
reports healthy.

That is not a hypothetical. Two prediction.pickem_bridge processes from four
days earlier held a SQLite write transaction, and for 45 minutes every write in
the system failed -- metrics, run logs, bet capture -- while `algo - bridge`
sat at State=Ready and the doctor said no failures.

Nothing was watching for it, and the reason is worth stating: the two checks
that came closest each had a good answer to a different question.
check_services probes PORTS, and a bound socket says nothing about WHO bound
it. check_scheduled_tasks reads Last Result, which was describing a task that
had correctly declined to start a second copy. The MISMATCH between them was
the signal, and no check compared them.

prediction.pickem_bridge itself was retired 2026-09-15 (superseded by
BoardLive.Relay, see run/doctor.py's SUPERVISED_MODULES comment) -- the
fixtures below use "algo - dashboards"/"run.dashboards" (still real,
supervised, continuously-running) to exercise the SAME check_orphans logic
this incident is why the check exists at all.
"""

import csv
import io

import pytest

from run import doctor


def _tasks_csv(rows):
    """schtasks /fo csv /v output, as the doctor parses it."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["TaskName", "Status", "Last Result"])
    w.writeheader()
    for name, status in rows:
        w.writerow({"TaskName": f"\\{name}", "Status": status,
                    "Last Result": "0"})
    return buf.getvalue()


@pytest.fixture()
def system(monkeypatch):
    """Set the task states and the running processes independently.

    "algo - svc" / "run.svc" is a stand-in second supervised service. The
    real second one was prediction.pickem_ui / "algo - ui", retired
    2026-09-16; the check needs two to show one orphaned beside one healthy.
    """
    monkeypatch.setitem(doctor.SUPERVISED_MODULES, "run.svc", "algo - svc")

    def setup(tasks, modules):
        class _R:
            stdout = _tasks_csv(tasks)

        monkeypatch.setattr(doctor.subprocess, "run",
                            lambda *a, **kw: _R())
        monkeypatch.setattr(
            doctor, "_python_processes",
            lambda: [{"ProcessId": 100 + i,
                      "CommandLine": f".venv\\python.exe -m {m}"}
                     for i, m in enumerate(modules)])
    return setup


# ------------------------------------------------------------ the outage

def test_a_task_that_is_idle_while_its_processes_run(system):
    """The live failure, exactly as it presented (module renamed -- see the
    module docstring -- the shape of the fault is what this locks in)."""
    system([("algo - dashboards", "Ready"), ("algo - svc", "Running")],
           ["run.dashboards", "run.dashboards",
            "run.svc"])

    c = doctor.check_orphans()
    assert c.status != doctor.OK
    assert "ORPHANED" in c.detail
    assert "run.dashboards" in c.detail
    assert "2 proc" in c.detail
    assert "algo - dashboards" in c.detail


def test_the_fix_hint_names_the_consequence(system):
    """A hint that only says "restart it" does not convey that this can stop
    every write in the system."""
    system([("algo - dashboards", "Ready")], ["run.dashboards"])
    assert "write lock" in doctor.check_orphans().fix


def test_a_supervised_module_with_processes_is_healthy(system):
    system([("algo - svc", "Running")], ["run.svc"])
    assert doctor.check_orphans().status == doctor.OK


def test_an_idle_task_with_no_processes_is_healthy(system):
    """A stopped service is check_services' business, not this check's."""
    system([("algo - dashboards", "Ready")], [])
    assert doctor.check_orphans().status == doctor.OK


# ------------------------------------------------------- the other direction

def test_a_task_running_nothing_is_a_ghost(system):
    """The scheduler believes it started something that is not there."""
    system([("algo - svc", "Running")], [])
    c = doctor.check_orphans()
    assert c.status != doctor.OK
    assert "GHOST" in c.detail
    assert "algo - svc" in c.detail


def test_both_directions_are_reported_together(system):
    system([("algo - dashboards", "Ready"), ("algo - svc", "Running")],
           ["run.dashboards"])
    d = doctor.check_orphans().detail
    assert "ORPHANED" in d and "GHOST" in d


# --------------------------------------------------- what it does NOT claim

def test_an_unregistered_task_is_skipped(system):
    """Registration is check_scheduled_tasks' job. Reporting it here as well
    would mean one cause raising two different-sounding faults."""
    system([("algo - svc", "Running")], ["run.svc"])
    assert doctor.check_orphans().status == doctor.OK


def test_only_continuous_modules_are_supervised():
    """A BATCH job is expected to have no process almost all the time, so its
    absence says nothing and would be a permanent false ghost."""
    assert set(doctor.SUPERVISED_MODULES) == {"run.dashboards"}
    assert "batch_pickem.daily" not in doctor.SUPERVISED_MODULES
    assert "run.sample_metrics" not in doctor.SUPERVISED_MODULES


def test_an_unreadable_process_list_warns_rather_than_clearing(monkeypatch):
    """None, not []. An empty list would read as "nothing is running", which
    is a far stronger claim than "I could not look" -- and it would report
    every supervised task as a ghost."""
    class _R:
        stdout = _tasks_csv([("algo - svc", "Running")])

    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **kw: _R())
    monkeypatch.setattr(doctor, "_python_processes", lambda: None)

    c = doctor.check_orphans()
    assert c.status == doctor.WARN
    assert "could not list processes" in c.detail
    assert "GHOST" not in c.detail


def test_an_unreadable_task_list_warns(monkeypatch):
    def boom(*a, **kw):
        raise OSError("schtasks missing")

    monkeypatch.setattr(doctor.subprocess, "run", boom)
    c = doctor.check_orphans()
    assert c.status == doctor.WARN
    assert "could not query tasks" in c.detail


def test_the_check_is_registered():
    assert doctor.check_orphans in doctor.CHECKS
