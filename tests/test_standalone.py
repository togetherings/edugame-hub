"""The standalone server: nicknames, the admin password, CSRF, and data kept between runs."""
import http.cookiejar
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from edugame_hub import registry, standalone
from tests.helpers import TEST_GAMES


class Browser(object):
    """A tiny browser: keeps cookies, doesn't follow redirects, reads the page's CSRF token."""

    def __init__(self, base):
        self.base = base
        self.jar = http.cookiejar.CookieJar()

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None

        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), NoRedirect)
        self.csrf = ""

    def open(self, path, data=None, headers=None, form=None):
        headers = dict(headers or {})
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif data is not None and not isinstance(data, bytes):
            data = json.dumps(data).encode()
            headers.setdefault("Content-Type", "application/json")
            headers.setdefault("X-CSRFToken", self.csrf)
        req = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            res = self.opener.open(req)
            return res.status, res.headers, res.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    def page(self):
        status, _, body = self.open("/")
        m = re.search(r'name="csrf-token" content="([^"]*)"', body)
        self.csrf = m.group(1) if m else ""
        return status, body

    def api(self, path, data=None, headers=None):
        status, _, body = self.open("/api/" + path, data, headers)
        return status, json.loads(body or "{}")


@pytest.fixture
def hub(tmp_path, monkeypatch):
    for name in ("EDUGAME_HUB_HOME", "EDUGAME_HUB_PATH"):
        monkeypatch.delenv(name, raising=False)
    servers = []

    def start():
        server = standalone.make_server(str(tmp_path / "data"), "127.0.0.1", 0, games=[TEST_GAMES])
        server.RequestHandlerClass.quiet = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        registry.discover(refresh=True)
        return server, "http://127.0.0.1:%d" % server.server_address[1]

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()
        s.RequestHandlerClass.store.close()
    registry.USE_CHANNELS = True
    standalone.Handler.setup_token = None
    registry.discover(refresh=True)


def test_players_choose_a_name_and_keep_their_saves(hub):
    server, base = hub()
    b = Browser(base)
    status, _, body = b.open("/")
    assert status == 200 and 'href="name"' in body and "location.hash" in body
    assert b.api("games")[0] == 401
    status, headers, _ = b.open("/name", form={"name": "  Amina   K ", "next": "#/play/g-x"})
    assert status == 303 and headers["Location"] == "./#/play/g-x"
    status, body = b.page()
    assert status == 200 and "Amina K" in body and 'content="standalone"' in body
    status, data = b.api("games")
    assert status == 200 and data["me"] == {"name": "Amina K", "role": "learner", "can_install": False}
    assert data["platform"]["name"] == "edugame-hub" and data["platform"]["host"] == "standalone"
    tally = "g-org.togetherings.tally"
    assert any(g["key"] == tally for g in data["games"])
    status, session = b.api("games/" + tally)
    assert status == 200 and session["platform"]["host"] == "standalone" and session["play_url"].startswith("play/")
    # The SDK is served inside the game's address.
    assert b.open("/" + session["play_url"] + "__edugame_hub__/sdk.js")[0] == 200
    # POSTs need the page's CSRF token, and must not come from another site.
    assert b.api("games/%s/state" % tally, {"data": {"count": 3}}, {"X-CSRFToken": "nope"})[0] == 403
    assert b.api("games/%s/state" % tally, {"data": {"count": 3}}, {"Origin": "http://evil.example"})[0] == 403
    assert b.api("games/%s/state" % tally, {"data": {"count": 3}})[0] == 200
    # Learners can't do coaches' or administrators' things.
    assert b.api("status")[0] == 403
    assert b.api("games/%s/settings" % tally)[0] == 403

    # The same name (any letter case) on another device gets the same save back, after a restart.
    server.shutdown()
    server.server_close()
    _, base2 = hub()
    other = Browser(base2)
    other.open("/name", form={"name": "amina k"})
    other.page()
    assert other.api("games/%s/state" % tally)[1] == {"data": {"count": 3}}


def test_names_are_checked(hub):
    _, base = hub()
    b = Browser(base)
    for bad in ("", "   ", "Admin", "ADMINISTRATOR"):
        status, _, body = b.open("/name", form={"name": bad})
        assert status == 200 and 'class="err"' in body
    status, headers, _ = b.open("/name", form={"name": "x" * 50, "next": "https://evil.example/"})
    assert status == 303 and headers["Location"] == "./"
    b.page()
    assert b.api("games")[1]["me"]["name"] == "x" * standalone.NAME_MAX


def test_the_admin_password(hub, tmp_path):
    server, base = hub()
    token = standalone.Handler.setup_token
    assert token
    b = Browser(base)
    # Without the setup code from the terminal, nobody can set the password.
    status, _, body = b.open("/admin")
    assert status == 200 and "set-password" in body
    status, _, body = b.open("/admin", form={"token": "guess", "password": "longenough", "again": "longenough"})
    assert 'class="err"' in body and not server.RequestHandlerClass.data.has_password()
    status, _, body = b.open("/admin", form={"token": token, "password": "short", "again": "short"})
    assert 'class="err"' in body
    status, headers, _ = b.open("/admin", form={"token": token, "password": "longenough", "again": "longenough"})
    assert status == 303 and standalone.Handler.setup_token is None
    b.page()
    status, data = b.api("games")
    assert data["me"]["role"] == "admin" and data["me"]["can_install"]
    assert b.api("status")[0] == 200
    status, data = b.api("classes")
    assert data["classes"] == [{"id": standalone.EVERYONE, "name": "Everyone"}]
    # A challenge for everyone shows up for learners.
    key = "g-org.togetherings.number-hunt"
    status, made = b.api("games/%s/challenges" % key, {"title": "Friday", "class_id": standalone.EVERYONE})
    assert status == 201, made
    learner = Browser(base)
    learner.open("/name", form={"name": "Ben"})
    learner.page()
    cards = {g["key"]: g for g in learner.api("games")[1]["games"]}
    assert [c["title"] for c in cards[key]["challenges"]] == ["Friday"]

    # Signing out, and a wrong password.
    status, headers, _ = b.open("/admin/sign-out", form={})
    assert status == 303
    assert b.api("games")[0] == 401
    status, _, body = b.open("/admin", form={"password": "wrong-one"})
    assert 'class="err"' in body
    status, _, _ = b.open("/admin", form={"password": "longenough"})
    assert status == 303
    b.page()
    assert b.api("games")[1]["me"]["role"] == "admin"
    # Changing the password signs everyone out of the admin account.
    server.RequestHandlerClass.data.set_password("another-password")
    os.utime(server.RequestHandlerClass.data.file("admin.json"))
    data_file = server.RequestHandlerClass.data.file("admin.json")
    with open(data_file) as f:
        record = json.load(f)
    record["changed"] += 1
    with open(data_file, "w") as f:
        json.dump(record, f)
    assert b.api("games")[0] == 401
