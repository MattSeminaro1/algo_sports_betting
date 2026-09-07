"""The preflight checks.

The doctor's whole value is being trusted on a machine nobody has run this on
before, so the tests are about it not lying in either direction: no green tick
for something absent, and no red cross for something that was always fine.

The `requests` case is why this file exists. The first version of check_packages
listed `requests` as required and reported FAIL on a perfectly good install --
every HTTP call in this project goes through curl_cffi, which impersonates a
browser's TLS fingerprint, and the plain library would be refused by the very
bot protection the scraper exists to defeat.
"""

import json

import pytest

from run import doctor
from run.doctor import FAIL, OK, WARN


class TestPackages:
    def test_it_does_not_require_plain_requests(self):
        """Regression. Nothing imports it; curl_cffi is the HTTP client here,
        and asking for `requests` failed a working install."""
        assert "requests" not in doctor.RUNTIME_MODULES

    def test_it_requires_what_is_actually_imported(self):
        for m in ("playwright", "curl_cffi", "websockets"):
            assert m in doctor.RUNTIME_MODULES

    def test_the_current_install_passes(self):
        assert doctor.check_packages().status == OK

    def test_pyarrow_absence_is_not_a_problem(self):
        """eventlog.compact() returns [] without it and the gzip path does the
        space saving anyway -- so it must never be reported as a fault."""
        assert doctor.check_optional_packages().status == OK


class TestConfig:
    def test_a_missing_config_fails(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        r = doctor.check_config()
        assert r.status == FAIL
        assert "gitignored" in r.fix

    def test_unparseable_json_fails_with_the_reason(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        (tmp_path / "config.local.json").write_text("{not json", encoding="utf-8")
        r = doctor.check_config()
        assert r.status == FAIL and "unparseable" in r.detail

    def test_a_missing_required_key_fails(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        (tmp_path / "config.local.json").write_text(
            json.dumps({"ntfy_topic": "x"}), encoding="utf-8")
        r = doctor.check_config()
        assert r.status == FAIL and "parlay_api_key" in r.detail

    def test_a_complete_config_passes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        (tmp_path / "config.local.json").write_text(
            json.dumps({"parlay_api_key": "k", "ntfy_topic": "t"}),
            encoding="utf-8")
        assert doctor.check_config().status == OK

    def test_it_never_prints_a_secret(self, tmp_path, monkeypatch):
        """A diagnostic that echoes a key into a terminal, a log or a pasted
        bug report has leaked it."""
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        secret = "SUPERSECRETKEYVALUE123"
        (tmp_path / "config.local.json").write_text(
            json.dumps({"parlay_api_key": secret, "ntfy_topic": "t"}),
            encoding="utf-8")
        r = doctor.check_config()
        assert secret not in r.detail and secret not in r.fix


class TestPrivateKey:
    def test_an_absent_key_path_is_fine(self, tmp_path, monkeypatch):
        """Kalshi is optional; not configuring it is not a fault."""
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        (tmp_path / "config.local.json").write_text(
            json.dumps({"parlay_api_key": "k"}), encoding="utf-8")
        assert doctor.check_private_key().status == OK

    def test_a_configured_but_missing_key_warns(self, tmp_path, monkeypatch):
        """The single easiest thing to leave behind in a migration -- it lives
        outside the tree and its absence surfaces much later as an unrelated
        file-not-found."""
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        (tmp_path / "config.local.json").write_text(
            json.dumps({"kalshi_private_key_path": "nope.pem"}), encoding="utf-8")
        r = doctor.check_private_key()
        assert r.status == WARN and "NOT FOUND" in r.detail

    def test_a_present_key_passes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        (tmp_path / "k.pem").write_text("x", encoding="utf-8")
        (tmp_path / "config.local.json").write_text(
            json.dumps({"kalshi_private_key_path": "k.pem"}), encoding="utf-8")
        assert doctor.check_private_key().status == OK


class TestBrowserProfile:
    def test_a_missing_profile_fails(self, tmp_path, monkeypatch):
        """It is the credential. No password exists anywhere in this project:
        the scraper reuses a profile a human signed in once."""
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        r = doctor.check_browser_profile()
        assert r.status == FAIL
        assert "migration bundle" in r.fix

    def test_a_profile_with_no_cookies_warns(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        p = tmp_path / ".browser_profile"
        p.mkdir()
        (p / "Preferences").write_text("{}", encoding="utf-8")
        r = doctor.check_browser_profile()
        assert r.status == WARN and "sign in" in r.fix

    def test_a_profile_with_cookies_passes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(doctor, "ROOT", tmp_path)
        d = tmp_path / ".browser_profile" / "Default" / "Network"
        d.mkdir(parents=True)
        (d / "Cookies").write_bytes(b"x" * 100)
        assert doctor.check_browser_profile().status == OK


class TestArchive:
    def test_it_reports_the_real_counts(self):
        r = doctor.check_archive()
        assert "graded legs" in r.detail

    def test_an_empty_archive_warns_rather_than_fails(self, monkeypatch):
        """A fresh box with no data is a state to fix, not a broken install --
        and backfill can rebuild it from the raw payloads."""
        from shared import outcomestore
        monkeypatch.setattr(outcomestore, "graded_legs", lambda **k: [])
        r = doctor.check_archive()
        assert r.status == WARN and "backfill" in r.fix


class TestScheduledTasks:
    def test_every_job_the_installer_registers_is_expected(self):
        """A job in install_tasks.ps1 that doctor does not look for can go
        unregistered forever without anyone noticing -- which is the failure
        mode this check exists for."""
        text = (doctor.ROOT / "install_tasks.ps1").read_text(encoding="utf-8")
        import re
        # Services are long-running and started at logon rather than on a
        # schedule, so they are deliberately outside EXPECTED_TASKS -- doctor
        # checks that the DAILY JOBS are registered, and a service being down
        # is a different question with a different answer.
        #
        # Split on the installer's OWN structure ($Tasks = services, $Jobs =
        # scheduled) instead of restating the service names here. The list was
        # restated, and adding "algo - stream" to $Tasks failed this test for
        # the one reason it is not meant to catch: a correctly-declared service
        # that a second copy of the list had not heard about.
        head, _, tail = text.partition("$Jobs")
        names = lambda s: set(re.findall(r'Name\s*=\s*"(algo - [^"]+)"', s))
        services, jobs = names(head), names(tail)
        assert services, "no services parsed -- did $Tasks move or get renamed?"
        assert jobs == set(doctor.EXPECTED_TASKS)

    def test_no_task_name_contains_a_colon(self):
        """Task Scheduler treats ':' as a namespace separator and rejects the
        name with a bare 'The parameter is incorrect'. Six tasks once printed
        'registered' without existing."""
        for t in doctor.EXPECTED_TASKS:
            assert ":" not in t


class TestRunAll:
    def test_one_exploding_check_does_not_hide_the_rest(self, monkeypatch):
        def _boom():
            raise RuntimeError("check exploded")

        monkeypatch.setattr(doctor, "CHECKS", (_boom, doctor.check_python))
        results = doctor.run_all()
        assert len(results) == 2
        assert results[0].status == FAIL
        assert results[1].status == OK

    def test_every_failing_check_offers_a_fix(self):
        """A red cross with no next step is a worse experience than no check:
        it tells you that you are stuck without telling you how to move."""
        for r in doctor.run_all():
            if r.status == FAIL:
                assert r.fix, f"{r.name} fails with no fix line"
