"""Sisense profiles, credentials and the fetched bundle (1.4.0)."""
import pytest

from ts_cli import profile_ops
from ts_cli.sisense import client as sc


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    path = tmp_path / "sisense-profiles.json"
    monkeypatch.setitem(profile_ops.PROFILE_PATHS, "sisense", path)
    monkeypatch.setitem(sc.PROFILE_PATHS, "sisense", path)
    for v in ("SISENSE_URL", "SISENSE_TOKEN", "SISENSE_TOKEN_ACME_PROD"):
        monkeypatch.delenv(v, raising=False)
    return path


def test_dashboard_oid_from_id_or_url():
    oid = "6528b6319664710033b944c0"
    assert sc.dashboard_oid(oid) == oid
    assert sc.dashboard_oid(f"https://acme.sisense.com/app/main/dashboards/{oid}?x=1") == oid
    with pytest.raises(SystemExit):
        sc.dashboard_oid("not-a-dashboard")


def test_profile_holds_no_secret(profiles):
    e = sc.profile_entry("Acme Prod", "https://acme.sisense.com/")
    assert e == {"name": "Acme Prod", "url": "https://acme.sisense.com",
                 "token_env": "SISENSE_TOKEN_ACME_PROD", "keychain_service": "sisense-acme-prod"}
    sc.save_profile(e)
    sc.save_profile(e)                                   # same name replaces, not duplicates
    assert profile_ops.load_platform_profiles("sisense") == [e]


def test_resolve_reads_token_env_of_profile(profiles, monkeypatch):
    sc.save_profile(sc.profile_entry("Acme Prod", "https://acme.sisense.com"))
    monkeypatch.setenv("SISENSE_TOKEN_ACME_PROD", "t0k")
    assert sc.resolve() == ("https://acme.sisense.com", "t0k")
    assert sc.resolve("Acme Prod") == ("https://acme.sisense.com", "t0k")
    with pytest.raises(SystemExit):
        sc.resolve("Other")


def test_resolve_without_profile_uses_env_or_explains(profiles, monkeypatch):
    with pytest.raises(SystemExit, match="ts sisense connect"):
        sc.resolve()
    monkeypatch.setenv("SISENSE_URL", "https://x.sisense.com/")
    monkeypatch.setenv("SISENSE_TOKEN", "abc")
    assert sc.resolve() == ("https://x.sisense.com", "abc")


def test_bundle_assembles_dashboard_widgets_and_model(profiles, monkeypatch):
    monkeypatch.setenv("SISENSE_URL", "https://x.sisense.com")
    monkeypatch.setenv("SISENSE_TOKEN", "abc")
    oid = "6528b6319664710033b944c0"
    answers = {
        f"/api/v1/dashboards/{oid}": {"oid": oid, "datasource": {"title": "Jobs"}},
        f"/api/v1/dashboards/{oid}/widgets": [{"oid": "w1"}],
        "/api/v2/datamodels/schema?fields=oid,title": [{"oid": "m1", "title": "Jobs"}],
        "/api/v2/datamodels/m1/schema": {"datasets": []},
    }
    c = sc.SisenseClient()
    monkeypatch.setattr(c, "get", lambda path: answers[path])
    b = c.bundle(oid)
    assert b == {"dashboard": answers[f"/api/v1/dashboards/{oid}"], "widgets": [{"oid": "w1"}],
                 "datamodel": {"datasets": []}}
