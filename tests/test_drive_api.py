"""Direct Google Drive API tests — no real network, a fake service object
stands in for googleapiclient's fluent files().list/create/update chain."""

import re

import pytest

from stocksage import drive_api


class _Exec:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


def _content_of(media_body):
    """Extract the bytes/text a Media*Upload object was built with, for
    assertions, without needing real network I/O."""
    from googleapiclient.http import MediaFileUpload, MediaInMemoryUpload

    if isinstance(media_body, MediaInMemoryUpload):
        return media_body.getbytes(0, media_body.size())
    if isinstance(media_body, MediaFileUpload):
        from pathlib import Path

        return Path(media_body._filename).read_bytes()
    return None


class FakeFiles:
    """Mirrors service.files() being called fresh each time (as real Google
    API client usage does) — so no state may live on this object itself;
    the id counter must be derived from the shared db, not an instance var."""

    def __init__(self, db):
        self.db = db

    def list(self, q, spaces=None, fields=None, pageSize=None):
        name = re.search(r"name = '([^']*)'", q).group(1)
        parent_match = re.search(r"'([^']*)' in parents", q)
        parent = parent_match.group(1) if parent_match else None
        matches = [
            {"id": fid, "name": meta["name"]}
            for fid, meta in self.db.items()
            if meta["name"] == name
            and (parent is None or parent in meta.get("parents", []))
        ]
        return _Exec({"files": matches})

    def create(self, body, media_body=None, fields=None):
        fid = f"file{len(self.db) + 1}"
        while fid in self.db:  # defensive against any future deletion support
            fid = f"file{int(fid[4:]) + 1}"
        self.db[fid] = {
            "name": body["name"],
            "parents": body.get("parents", []),
            "mimeType": body.get("mimeType"),
            "content": _content_of(media_body) if media_body else None,
        }
        return _Exec({"id": fid})

    def update(self, fileId, media_body=None):
        if media_body is not None:
            self.db[fileId]["content"] = _content_of(media_body)
        return _Exec({"id": fileId})

    def get_media(self, fileId):
        return _Exec(self.db[fileId]["content"])


class FakeDriveService:
    def __init__(self):
        self.db: dict[str, dict] = {}

    def files(self):
        return FakeFiles(self.db)


# --- find_file / ensure_folder ---

def test_find_file_none_when_absent():
    svc = FakeDriveService()
    assert drive_api.find_file(svc, "missing.json") is None


def test_ensure_folder_creates_once_then_reuses():
    svc = FakeDriveService()
    fid1 = drive_api.ensure_folder(svc, "StockSage")
    fid2 = drive_api.ensure_folder(svc, "StockSage")
    assert fid1 == fid2
    assert svc.db[fid1]["mimeType"] == drive_api.FOLDER_MIME


# --- upload_or_update: create then true in-place update ---

def test_upload_or_update_creates_then_updates_in_place():
    svc = FakeDriveService()
    folder_id = drive_api.ensure_folder(svc)
    fid1 = drive_api.upload_or_update(
        svc, "StockSage Brief.json", '{"v":1}', "application/json", folder_id
    )
    assert svc.db[fid1]["content"] == b'{"v":1}'

    fid2 = drive_api.upload_or_update(
        svc, "StockSage Brief.json", '{"v":2}', "application/json", folder_id
    )
    assert fid1 == fid2  # same file, not a duplicate
    assert svc.db[fid1]["content"] == b'{"v":2}'  # true update in place
    # Exactly one file with this name exists, ever.
    assert sum(1 for m in svc.db.values() if m["name"] == "StockSage Brief.json") == 1


def test_upload_or_update_scopes_by_folder():
    """Same filename in two different folders must not collide."""
    svc = FakeDriveService()
    f1 = drive_api.ensure_folder(svc, "FolderA")
    f2 = drive_api.ensure_folder(svc, "FolderB")
    id1 = drive_api.upload_or_update(svc, "x.json", "a", "application/json", f1)
    id2 = drive_api.upload_or_update(svc, "x.json", "b", "application/json", f2)
    assert id1 != id2


# --- publish_via_api end to end ---

def test_publish_via_api_writes_all_three_files(tmp_path, monkeypatch):
    svc = FakeDriveService()
    monkeypatch.setattr(drive_api, "get_service", lambda: svc)

    snap = tmp_path / "brain-snapshot.db"
    snap.write_bytes(b"fake-sqlite-bytes")

    result = drive_api.publish_via_api(
        '{"as_of": "now"}', "# Playbook v3", snap
    )
    names = set(result["files"])
    assert names == {
        "StockSage Brief.json", "StockSage Routine Playbook.md", "brain-snapshot.db"
    }
    folder_id = result["folder_id"]
    for fid in result["files"].values():
        assert folder_id in svc.db[fid]["parents"]
    brief_id = result["files"]["StockSage Brief.json"]
    assert svc.db[brief_id]["content"] == b'{"as_of": "now"}'


def test_publish_via_api_second_call_updates_not_duplicates(tmp_path, monkeypatch):
    svc = FakeDriveService()
    monkeypatch.setattr(drive_api, "get_service", lambda: svc)
    snap = tmp_path / "brain-snapshot.db"
    snap.write_bytes(b"v1")

    drive_api.publish_via_api('{"n":1}', "playbook v1", snap)
    snap.write_bytes(b"v2")
    drive_api.publish_via_api('{"n":2}', "playbook v2", snap)

    # Still exactly one of each file — never accumulates dated duplicates.
    assert len([m for m in svc.db.values() if m["name"] == "StockSage Brief.json"]) == 1
    brief = next(m for m in svc.db.values() if m["name"] == "StockSage Brief.json")
    assert brief["content"] == b'{"n":2}'


def test_publish_via_api_skips_missing_snapshot(tmp_path, monkeypatch):
    svc = FakeDriveService()
    monkeypatch.setattr(drive_api, "get_service", lambda: svc)
    result = drive_api.publish_via_api("{}", "playbook", tmp_path / "nope.db")
    assert "brain-snapshot.db" not in result["files"]


# --- configuration / graceful failure ---

def test_get_service_raises_helpful_error_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_api, "CREDENTIALS_PATH", tmp_path / "nope.json")
    with pytest.raises(drive_api.DriveNotConfigured, match="One-time setup"):
        drive_api.get_service()


def test_credentials_available(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_api, "CREDENTIALS_PATH", tmp_path / "creds.json")
    assert drive_api.credentials_available() is False
    (tmp_path / "creds.json").write_text("{}")
    assert drive_api.credentials_available() is True


def test_escape_prevents_query_injection():
    assert drive_api._escape("it's a test") == "it\\'s a test"


# --- download_file / pull_brain_snapshot ---

def test_download_file_none_when_absent():
    svc = FakeDriveService()
    folder_id = drive_api.ensure_folder(svc)
    assert drive_api.download_file(svc, "brain-snapshot.db", folder_id) is None


def test_download_file_returns_uploaded_bytes():
    svc = FakeDriveService()
    folder_id = drive_api.ensure_folder(svc)
    drive_api.upload_or_update(
        svc, "brain-snapshot.db", "sqlite-bytes", "application/x-sqlite3", folder_id
    )
    assert drive_api.download_file(svc, "brain-snapshot.db", folder_id) == b"sqlite-bytes"


def test_pull_brain_snapshot_downloads_when_present(tmp_path, monkeypatch):
    svc = FakeDriveService()
    monkeypatch.setattr(drive_api, "get_service", lambda: svc)
    folder_id = drive_api.ensure_folder(svc)
    drive_api.upload_or_update(
        svc, "brain-snapshot.db", "the-brain", "application/x-sqlite3", folder_id
    )

    dest = tmp_path / "pulled" / "brain.db"
    result = drive_api.pull_brain_snapshot(dest)
    assert result == dest
    assert dest.read_bytes() == b"the-brain"


def test_pull_brain_snapshot_none_when_nothing_published(tmp_path, monkeypatch):
    svc = FakeDriveService()
    monkeypatch.setattr(drive_api, "get_service", lambda: svc)
    assert drive_api.pull_brain_snapshot(tmp_path / "pulled.db") is None


# --- headless env-var token seeding (no browser, e.g. a cloud session) ---

def test_headless_seeding_from_env_var_needs_no_credentials_file(tmp_path, monkeypatch):
    """A machine with STOCKSAGE_DRIVE_TOKEN set must authenticate without
    ever touching drive_credentials.json — the whole point of headless
    seeding is that a cloud session never runs the interactive flow."""
    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(drive_api, "TOKEN_PATH", tmp_path / "drive_token.json")
    monkeypatch.setattr(drive_api, "CREDENTIALS_PATH", tmp_path / "never-created.json")
    monkeypatch.setenv(drive_api.TOKEN_ENV_VAR, '{"seeded": "token"}')

    fake_creds = type("FakeCreds", (), {"valid": True, "expired": False, "refresh_token": None})()
    monkeypatch.setattr(Credentials, "from_authorized_user_file", lambda *a, **k: fake_creds)
    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: "FAKE_SERVICE")

    service = drive_api.get_service()
    assert service == "FAKE_SERVICE"
    assert drive_api.TOKEN_PATH.read_text() == '{"seeded": "token"}'
    assert not drive_api.CREDENTIALS_PATH.exists()


def test_headless_seeding_does_not_overwrite_an_existing_token(tmp_path, monkeypatch):
    from google.oauth2.credentials import Credentials

    token_path = tmp_path / "drive_token.json"
    token_path.write_text('{"real": "token"}')
    monkeypatch.setattr(drive_api, "TOKEN_PATH", token_path)
    monkeypatch.setenv(drive_api.TOKEN_ENV_VAR, '{"seeded": "should-not-land"}')

    fake_creds = type("FakeCreds", (), {"valid": True, "expired": False, "refresh_token": None})()
    monkeypatch.setattr(Credentials, "from_authorized_user_file", lambda *a, **k: fake_creds)
    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: "FAKE_SERVICE")

    drive_api.get_service()
    assert token_path.read_text() == '{"real": "token"}'


def test_no_token_no_env_var_no_credentials_raises_helpful_error(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_api, "TOKEN_PATH", tmp_path / "no_token.json")
    monkeypatch.setattr(drive_api, "CREDENTIALS_PATH", tmp_path / "no_creds.json")
    monkeypatch.delenv(drive_api.TOKEN_ENV_VAR, raising=False)
    with pytest.raises(drive_api.DriveNotConfigured, match="One-time setup"):
        drive_api.get_service()


# --- expired refresh token (the once-a-week Drive outage) ---


def test_expired_refresh_token_explains_itself_and_clears_the_token(tmp_path, monkeypatch):
    """Google reports every dead grant as a bare 'invalid_grant'. The owner
    must get the real cause and a command, not that string."""
    token = tmp_path / "drive_token.json"
    token.write_text('{"refresh_token": "dead"}')
    monkeypatch.setattr(drive_api, "TOKEN_PATH", token)
    monkeypatch.setattr(drive_api, "STATE_DIR", tmp_path)

    class DeadCreds:
        valid = False
        expired = True
        refresh_token = "dead"

        def refresh(self, _request):
            raise Exception("('invalid_grant: Bad Request', {'error': 'invalid_grant'})")

    # get_service imports Credentials lazily, so patch it at the source.
    import google.oauth2.credentials as goc

    monkeypatch.setattr(
        goc.Credentials, "from_authorized_user_file",
        staticmethod(lambda *a, **k: DeadCreds()),
    )

    with pytest.raises(drive_api.DriveAuthExpired) as caught:
        drive_api.get_service()

    message = str(caught.value)
    assert "expired" in message.lower()
    assert "Testing" in message and "7 days" in message   # the actual cause
    assert "publish-drive" in message                     # and the way out
    # The dead token is cleared so the next run can re-consent instead of
    # failing the same way forever.
    assert not token.exists()


def test_expired_token_is_distinguishable_from_never_configured():
    """catch_up_from_drive must stay quiet for one and shout for the other."""
    assert issubclass(drive_api.DriveAuthExpired, drive_api.DriveNotConfigured)
    assert drive_api._is_dead_refresh_token(Exception("invalid_grant: Bad Request"))
    assert not drive_api._is_dead_refresh_token(Exception("connection reset by peer"))


# --- the playbook must never move backwards ---


def test_playbook_version_parses_the_header():
    assert drive_api.playbook_version(
        "# Agentic Trading Routine — Playbook (v11, 2026-08-10)\n\nbody"
    ) == 11
    assert drive_api.playbook_version("# Playbook (v7, 2026-07-17)") == 7
    assert drive_api.playbook_version("# no version here") is None
    assert drive_api.playbook_version("") is None


def _drive_with_playbook(text):
    """A fake Drive already holding a playbook of the given text."""
    service = FakeDriveService()
    folder = drive_api.ensure_folder(service)
    drive_api.upload_or_update(
        service, drive_api.PLAYBOOK_NAME, text, "text/markdown", folder
    )
    return service, folder


def test_publishing_an_older_playbook_is_refused():
    """A stale checkout published a v7 playbook over v10 overnight and the
    routine woke up running superseded risk rules. Publishing must never be
    able to move the playbook backwards."""
    service, folder = _drive_with_playbook("# Playbook (v10, 2026-08-10)\nnew rules")
    downgrade, remote_v, local_v = drive_api.would_downgrade_playbook(
        service, folder, "# Playbook (v7, 2026-07-17)\nold rules"
    )
    assert downgrade is True
    assert (remote_v, local_v) == (10, 7)


def test_publishing_the_same_or_newer_playbook_is_allowed():
    service, folder = _drive_with_playbook("# Playbook (v10, 2026-08-10)\nrules")
    for text, expected_local in (
        ("# Playbook (v10, 2026-08-11)\nrules", 10),
        ("# Playbook (v11, 2026-08-11)\nrules", 11),
    ):
        downgrade, _, local_v = drive_api.would_downgrade_playbook(service, folder, text)
        assert downgrade is False
        assert local_v == expected_local


def test_first_ever_publish_is_allowed():
    service = FakeDriveService()
    folder = drive_api.ensure_folder(service)
    downgrade, remote_v, _ = drive_api.would_downgrade_playbook(
        service, folder, "# Playbook (v11, 2026-08-11)\nrules"
    )
    assert downgrade is False and remote_v is None


def test_publish_skips_the_playbook_but_still_refreshes_the_brief(tmp_path, monkeypatch):
    """The brief describes right now and is always safe to refresh; only the
    playbook is held back."""
    service, folder = _drive_with_playbook("# Playbook (v10, 2026-08-10)\nnew rules")
    monkeypatch.setattr(drive_api, "get_service", lambda: service)
    monkeypatch.setattr(drive_api, "ensure_folder", lambda svc, name=drive_api.FOLDER_NAME: folder)

    out = drive_api.publish_via_api(
        '{"as_of": "now"}', "# Playbook (v7, 2026-07-17)\nold rules", tmp_path / "none.db"
    )
    assert drive_api.BRIEF_NAME in out["files"]          # brief refreshed
    assert drive_api.PLAYBOOK_NAME not in out["files"]   # playbook untouched
    assert "playbook_skipped" in out
    assert "v10" in out["playbook_skipped"] and "v7" in out["playbook_skipped"]
    # And Drive still holds the newer text.
    still = drive_api.download_file(service, drive_api.PLAYBOOK_NAME, folder)
    assert b"v10" in still


def test_a_machine_without_the_account_fills_it_from_drives_copy(tmp_path, monkeypatch):
    """The cloud runner has no account number; a new playbook it publishes must
    keep the number Drive's copy already carries, never blank it."""
    service, folder = _drive_with_playbook("# Playbook (v13, 2026-10-28)\ntrade only (#123456789).")
    monkeypatch.setattr(drive_api, "get_service", lambda: service)
    monkeypatch.setattr(drive_api, "ensure_folder", lambda svc, name=drive_api.FOLDER_NAME: folder)
    out = drive_api.publish_via_api("{}", "# Playbook (v14, 2026-10-29)\ntrade only (#{{AGENTIC_ACCOUNT}}).",
                                    tmp_path / "none.db")
    assert drive_api.PLAYBOOK_NAME in out["files"]
    text = drive_api.download_file(service, drive_api.PLAYBOOK_NAME, folder).decode()
    assert "v14" in text and "(#123456789)" in text and "{{" not in text


def test_a_blank_account_never_replaces_a_filled_one_it_cannot_read(tmp_path, monkeypatch):
    service, folder = _drive_with_playbook("# Playbook (v13, 2026-10-28)\nno number here")
    assert drive_api.fill_account_from_drive(service, folder, "(#{{AGENTIC_ACCOUNT}})") is None
    first = FakeDriveService()
    empty = drive_api.ensure_folder(first)
    assert drive_api.fill_account_from_drive(first, empty, "x {{AGENTIC_ACCOUNT}}") == "x {{AGENTIC_ACCOUNT}}"


def test_a_pasted_token_keeps_working_with_its_quotes():
    tok = '{"token": "x", "refresh_token": "y"}'
    for raw in (tok, f"'{tok}'", f'"{tok}"', f"  '{tok}'\n"):
        assert drive_api.clean_token(raw) == tok
    assert drive_api.clean_token("") is None and drive_api.clean_token(None) is None


class _FakeDriveHttp:
    """Plain-HTTPS Drive, in memory: token refresh, list, read, create, overwrite."""

    def __init__(self):
        self.files, self.n, self.refreshes = {}, 0, 0

    def __call__(self, method, url, headers, body):
        import json
        import re
        from urllib.parse import parse_qs, unquote, urlparse

        if "oauth2" in url:
            self.refreshes += 1
            return 200, json.dumps({"access_token": "a"}).encode()
        assert headers["Authorization"] == "Bearer a"
        u = urlparse(url)
        qs = parse_qs(u.query)
        if method == "GET" and u.path.endswith("/files"):
            q = qs["q"][0]
            name = re.search(r"name = '([^']*)'", q).group(1)
            parent = re.search(r"'([^']*)' in parents", q)
            hits = [{"id": i, "name": f["name"]} for i, f in self.files.items()
                    if f["name"] == name and (not parent or parent.group(1) in f["parents"])]
            return 200, json.dumps({"files": hits[:1]}).encode()
        if method == "GET" and qs.get("alt") == ["media"]:
            return 200, self.files[unquote(u.path.rsplit("/", 1)[1])]["data"]
        if method == "POST":
            self.n += 1
            fid = f"f{self.n}"
            if "multipart" in headers.get("Content-Type", ""):
                parts = body.split(b"\r\n\r\n")
                meta = json.loads(parts[1].split(b"\r\n")[0])
                data = parts[2].rsplit(b"\r\n--", 1)[0]
            else:
                meta, data = json.loads(body), b""
            self.files[fid] = {"name": meta["name"], "parents": meta.get("parents", []), "data": data}
            return 200, json.dumps({"id": fid}).encode()
        if method == "PATCH":
            self.files[u.path.rsplit("/", 1)[1]]["data"] = body
            return 200, b'{"id": "x"}'
        return 404, b"no"


def test_notes_work_with_no_google_packages_installed(monkeypatch, tmp_path):
    """The trading routine's cloud box may not manage to install the Google client;
    the note command must still read, append and publish over plain HTTPS."""
    from stocksage import journal

    fake = _FakeDriveHttp()
    drive = drive_api.RestDrive({"refresh_token": "r", "client_id": "c", "client_secret": "s"}, http=fake)
    monkeypatch.setattr(drive_api, "get_service", lambda: drive)
    monkeypatch.setattr(drive_api, "_media", lambda data, mime: drive_api._Media(data, mime))
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))

    journal.append_note("RUN | 2026-10-30T13:37Z | 104.68 | 38.04 | held all three")
    journal.append_note("TAG | 2026-10-30T13:40Z | BUY | XYZ | SAFE | pullback | 1 | 20.00 | dip in uptrend")
    journal.append_note("TAG | 2026-10-30T13:40Z | BUY | XYZ | SAFE | pullback | 1 | 20.00 | dip in uptrend")
    text = drive_api.read_drive_text(journal.TAGS_NAME)
    assert text.startswith("# One line") and text.count("TAG |") == 2 and "RUN | 2026-10-30T13:37Z" in text
    assert text.count("dip in uptrend") == 1, "a retried note is not added twice"
    s = journal.refresh_without_broker(None, upload=True)
    assert s["trader"]["last_run"].startswith("2026-10-30T13:37") and s["open"][0]["ticker"] == "XYZ"
    assert "CONFIDENCE" in drive_api.read_drive_text(journal.TRADES_NAME)
    assert fake.refreshes == 1, "one sign-in refresh per run, not per call"


def test_a_dead_sign_in_says_so_plainly():
    import pytest

    drive = drive_api.RestDrive({"refresh_token": "r"}, http=lambda *a: (400, b'{"error": "invalid_grant"}'))
    with pytest.raises(drive_api.DriveAuthExpired):
        drive.files().list(q="name = 'x'").execute()


# --- Several notes in one command (2026-11-09) ------------------------------------------

RUN_NOTE = "RUN | 2026-10-30T13:37Z | 104.68 | 38.04 | v36: held all three"
BUY_NOTE = "TAG | 2026-10-30T13:40Z | BUY | XYZ | SAFE | pullback | 1 | 20.00 | dip in uptrend, stop 19.00"
IDEA_NOTE = "IDEA | 2026-10-30T13:41Z | BUY | ABC | breakout | 31.50 | [LOW] waiting for volume"


def _note_drive(monkeypatch, tmp_path):
    fake = _FakeDriveHttp()
    drive = drive_api.RestDrive({"refresh_token": "r", "client_id": "c", "client_secret": "s"}, http=fake)
    monkeypatch.setattr(drive_api, "get_service", lambda: drive)
    monkeypatch.setattr(drive_api, "_media", lambda data, mime: drive_api._Media(data, mime))
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    return fake


def test_one_command_records_a_whole_run_with_one_write_and_one_rebuild(monkeypatch, tmp_path):
    from stocksage import journal

    _note_drive(monkeypatch, tmp_path)
    journal.append_note(RUN_NOTE.replace("13:37", "12:37"))            # the file exists already
    writes: list = []
    real = drive_api.upload_or_update
    monkeypatch.setattr(drive_api, "upload_or_update", lambda *a, **k: (writes.append(a[1]), real(*a, **k))[1])
    said: list = []
    rebuilt: list = []
    code = journal.note_command([BUY_NOTE, IDEA_NOTE, RUN_NOTE], refresh=rebuilt.append, out=said.append)
    assert code == 0 and writes == [journal.TAGS_NAME], "one write for three lines"
    assert len(rebuilt) == 1 and rebuilt[0].rstrip().endswith(RUN_NOTE), "one rebuild, from the text just written"
    assert [s for s in said if s.startswith("Recorded: ")] == [f"Recorded: {x}" for x in (BUY_NOTE, IDEA_NOTE, RUN_NOTE)]
    text = drive_api.read_drive_text(journal.TAGS_NAME)
    assert text.index(BUY_NOTE) < text.index(IDEA_NOTE) < text.index(RUN_NOTE)

    writes.clear()
    assert journal.note_command([BUY_NOTE, IDEA_NOTE, RUN_NOTE], refresh=rebuilt.append, out=said.append) == 0
    assert not writes and drive_api.read_drive_text(journal.TAGS_NAME) == text, "a retried command adds nothing"


def test_a_bad_line_is_refused_without_holding_the_good_ones_back(monkeypatch, tmp_path):
    from stocksage import journal

    _note_drive(monkeypatch, tmp_path)
    said: list = []
    code = journal.note_command([BUY_NOTE, "HELLO | not a note", RUN_NOTE], refresh=lambda t: None, out=said.append)
    assert code == 2
    text = drive_api.read_drive_text(journal.TAGS_NAME)
    assert BUY_NOTE in text and RUN_NOTE in text and "HELLO" not in text
    assert any(s.startswith("Not recorded: ") for s in said) and any("HELLO" in s for s in said)


def test_the_old_one_line_forms_still_work():
    from stocksage import journal

    assert journal.split_notes([RUN_NOTE]) == [RUN_NOTE]
    assert journal.split_notes(RUN_NOTE.split()) == [RUN_NOTE], "an unquoted line arrives word by word"
    assert journal.split_notes([BUY_NOTE + "\n" + IDEA_NOTE + "\n\n" + RUN_NOTE]) == [BUY_NOTE, IDEA_NOTE, RUN_NOTE]
    assert journal.split_notes(["stop | 2026-10-30T13:41Z | XYZ | 19.00 | 22.00", "tag | x"])[1] == "tag | x"


def test_a_failed_read_records_nothing_and_never_replaces_the_notes(monkeypatch, tmp_path):
    """The read used to swallow its error and pass for an empty file; the write that
    followed would have replaced every note with the header and the one new line."""
    from stocksage import journal

    _note_drive(monkeypatch, tmp_path)
    journal.append_note(BUY_NOTE)
    before = drive_api.read_drive_text(journal.TAGS_NAME)

    def down(*a, **k):
        raise OSError("drive is down")

    wrote: list = []
    monkeypatch.setattr(drive_api, "download_file", down)
    monkeypatch.setattr(drive_api, "upload_or_update", lambda *a, **k: wrote.append(a))
    said: list = []
    rebuilt: list = []
    assert journal.note_command([RUN_NOTE], refresh=rebuilt.append, out=said.append) == 1
    assert said[0].startswith("Not recorded (Drive): ") and not wrote and not rebuilt
    monkeypatch.undo()
    _ = before


def test_exec_resumable_chunks_and_retries_transient_timeout():
    calls = {"n": 0}

    class FakeResumableReq:
        def next_chunk(self):
            calls["n"] += 1
            if calls["n"] == 1:
                return (0.3, None)
            if calls["n"] == 2:
                raise TimeoutError("chunk stalled")
            if calls["n"] == 3:
                return (0.8, None)
            return (1.0, {"id": "snap-123"})

        def execute(self):
            raise AssertionError("execute() should not run when next_chunk() is available")

    assert drive_api._exec_resumable(FakeResumableReq()) == {"id": "snap-123"}
    assert calls["n"] == 4
