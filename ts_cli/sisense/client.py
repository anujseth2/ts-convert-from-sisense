"""Sisense REST access: profiles, credentials and the calls the skill needs.

A Sisense profile lives in ``~/.claude/sisense-profiles.json`` and holds a name, the server
URL and where the API token is kept, never the token itself. The token is read from the env
var ``SISENSE_TOKEN_<SLUG>`` or the OS keychain (service ``sisense-<slug>``, account
``token``). With no profile, ``SISENSE_URL`` + ``SISENSE_TOKEN`` env vars still work.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ts_cli.profile_ops import (PROFILE_PATHS, derive_env_var, derive_keychain_service,
                                load_platform_profiles, slugify)

ACCOUNT = "token"
_OID = re.compile(r"\b([0-9a-f]{24})\b")


def dashboard_oid(ref: str) -> str:
    """A dashboard id or any Sisense dashboard URL -> the 24-hex dashboard oid."""
    m = _OID.search(str(ref or ""))
    if not m:
        raise SystemExit(f"Not a Sisense dashboard id or URL: {ref}")
    return m.group(1)


def profile_entry(name: str, url: str) -> dict:
    slug = slugify(name)
    return {"name": name, "url": url.rstrip("/"),
            "token_env": derive_env_var("sisense", "token", slug),
            "keychain_service": derive_keychain_service("sisense", slug)}


def save_profile(entry: dict) -> Path:
    path = PROFILE_PATHS["sisense"]
    profiles = [p for p in load_platform_profiles("sisense") if p.get("name") != entry["name"]]
    profiles.append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"profiles": profiles}, indent=2))
    return path


def resolve(profile: str | None = None) -> tuple:
    """-> (url, token). Profile by name, else the only/first profile, else env vars."""
    profiles = load_platform_profiles("sisense")
    p = None
    if profile:
        p = next((x for x in profiles if x.get("name") == profile), None)
        if not p:
            raise SystemExit(f"No Sisense profile named '{profile}'. Run `ts sisense connect`.")
    elif profiles:
        p = profiles[0]
    if p is None:
        url, tok = os.environ.get("SISENSE_URL", ""), os.environ.get("SISENSE_TOKEN", "")
        if url and tok:
            return url.rstrip("/"), tok
        raise SystemExit("No Sisense connection. Run `ts sisense connect --name <name> "
                         "--url <https://your.sisense.com>` (the skill walks you through it).")
    tok = os.environ.get(p.get("token_env") or "", "")
    if not tok:
        try:
            import keyring
            tok = keyring.get_password(p.get("keychain_service")
                                       or derive_keychain_service("sisense", slugify(p["name"])),
                                       ACCOUNT) or ""
        except Exception:
            tok = ""
    if not tok:
        raise SystemExit(f"No API token stored for Sisense profile '{p['name']}'. Run "
                         f"`ts sisense connect --name \"{p['name']}\" --url {p['url']}` and store "
                         "the token with the command it prints.")
    return p["url"].rstrip("/"), tok


class SisenseClient:
    def __init__(self, profile: str | None = None):
        self.url, self._token = resolve(profile)

    def _req(self, method: str, path: str, **kw):
        import requests
        r = requests.request(method, self.url + path, timeout=300,
                             headers={"Authorization": f"Bearer {self._token}"}, **kw)
        if r.status_code in (401, 403):
            raise SystemExit(f"Sisense refused {path} ({r.status_code}). Check the token, and "
                             "that the user can see this content (reading a data model needs "
                             "a data designer or admin).")
        r.raise_for_status()
        return r.json()

    def get(self, path: str):
        return self._req("GET", path)

    def dashboards(self) -> list:
        return self.get("/api/v1/dashboards?fields=oid,title,datasource")

    def jaql(self, datasource: str, metadata: list, count: int = 100000) -> dict:
        import requests
        return self._req("POST", f"/api/datasources/{requests.utils.quote(datasource)}/jaql",
                         json={"datasource": datasource, "metadata": metadata, "count": count})

    def datamodel(self, title: str) -> dict:
        models = self.get("/api/v2/datamodels/schema?fields=oid,title")
        hit = next((m for m in models if m.get("title") == title), None)
        if not hit:
            raise SystemExit(f"Data model '{title}' not found or not visible to this user.")
        return self.get(f"/api/v2/datamodels/{hit['oid']}/schema")

    def bundle(self, dashboard_ref: str) -> dict:
        """The offline bundle the converter reads: {dashboard, widgets, datamodel}."""
        oid = dashboard_oid(dashboard_ref)
        dash = self.get(f"/api/v1/dashboards/{oid}")
        widgets = self.get(f"/api/v1/dashboards/{oid}/widgets")
        title = (dash.get("datasource") or {}).get("title")
        if not title:
            raise SystemExit("The dashboard names no data model.")
        return {"dashboard": dash, "widgets": widgets, "datamodel": self.datamodel(title)}
