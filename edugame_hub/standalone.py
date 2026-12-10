"""Edugame Hub on its own, without Kolibri: ``edugame-hub serve``.

Players choose a nickname (no passwords). One admin password unlocks what
Kolibri's coaches and administrators do: settings, challenges, results, resets,
and installing games. Everything is kept in one data folder:

    <data>/hub.sqlite3       results, saved data, challenges, rooms
    <data>/secret.key        signs cookies and game links (keep it private)
    <data>/admin.json        the admin password, hashed
    <data>/games/            games installed on the Setup page
    <data>/data-sources.json the Wikipedia file and photo packs chosen on the Setup page

Only the Python standard library is needed (libzim too, for Wiki BLAZE).
"""
import argparse
import getpass
import hashlib
import hmac
import html
import json
import os
import secrets
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import quote, urlsplit

from . import __version__, registry
from .httpserver import HubHandler, Signer
from .service import GameService, Player, PlatformError
from .store_sqlite import SQLiteStore

#: Everyone on one standalone server is in one group ("facility" in the service's words).
SITE = "5" * 32
#: The one class: everyone. Challenges are for everyone who plays here.
EVERYONE = "e" * 32
ADMIN_ID = "0" * 32
ADMIN_COOKIE_SECONDS = 12 * 60 * 60
NAME_MAX = 30
RESERVED_NAMES = {"admin", "administrator"}
PASSWORD_MIN = 8
PBKDF2_ROUNDS = 200000

DEFAULT_DATA = os.path.join(os.path.expanduser("~"), ".edugame-hub")


# ------------------------------------------------------------ the data folder


class DataFolder(object):
    def __init__(self, path):
        self.path = os.path.abspath(path)
        os.makedirs(self.path, exist_ok=True)

    def file(self, name):
        return os.path.join(self.path, name)

    def secret(self):
        path = self.file("secret.key")
        if not os.path.exists(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(32))
        with open(path) as f:
            return bytes.fromhex(f.read().strip())

    def has_password(self):
        return os.path.exists(self.file("admin.json"))

    def set_password(self, password):
        if len(password) < PASSWORD_MIN:
            raise ValueError("The password must be at least %d characters long." % PASSWORD_MIN)
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
        record = {"salt": salt.hex(), "hash": digest.hex(), "rounds": PBKDF2_ROUNDS,
                  "changed": int(time.time())}
        tmp = self.file("admin.json.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(record, f)
        os.replace(tmp, self.file("admin.json"))

    def check_password(self, password):
        try:
            with open(self.file("admin.json")) as f:
                record = json.load(f)
        except (OSError, ValueError):
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(record["salt"]),
                                     int(record.get("rounds", PBKDF2_ROUNDS)))
        return hmac.compare_digest(digest.hex(), record["hash"])

    def password_changed(self):
        try:
            with open(self.file("admin.json")) as f:
                return int(json.load(f).get("changed", 0))
        except (OSError, ValueError):
            return 0


def clean_name(text):
    """A nickname as it's kept: spaces tidied, at most NAME_MAX characters."""
    name = " ".join((text or "").split())[:NAME_MAX]
    if not name:
        raise ValueError("Type a name.")
    if name.casefold() in RESERVED_NAMES:
        raise ValueError("That name is kept for the administrator. Choose another.")
    if any(ord(c) < 32 for c in name):
        raise ValueError("Use letters, numbers and spaces.")
    return name


def player_id(name):
    """The same nickname always gets the same results back (letter case doesn't matter)."""
    return hashlib.sha256(("edugame-hub player:" + name.casefold()).encode("utf-8")).hexdigest()[:32]


def learner(name):
    return Player(player_id(name), name, SITE, class_ids={EVERYONE})


ADMIN = Player(ADMIN_ID, "Administrator", SITE, is_admin=True, coach_class_ids=None, class_ids={EVERYONE})


# ------------------------------------------------------------ small pages

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title><link rel="stylesheet" href="assets/app.css?v=%(version)s">
<style>
.solo{max-width:26rem;margin:4rem auto;padding:1.5rem;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius)}
.solo h1{margin-top:0}.solo label{display:block;font-weight:600;margin:.8rem 0 .3rem}
.solo input{width:100%%;box-sizing:border-box;padding:.55rem;font:inherit;border:1px solid var(--line);border-radius:6px;background:var(--sunk);color:var(--ink)}
.solo .err{color:var(--danger)}.solo .row{margin-top:1rem;display:flex;gap:.6rem;flex-wrap:wrap;align-items:center}
</style></head>
<body><main class="solo">%(body)s</main></body></html>"""

HUB_BAR = """
<style>body{padding-bottom:3rem}.toast{bottom:3.4rem}</style>
<div class="hub-bar" style="position:fixed;left:0;right:0;bottom:0;z-index:50;display:flex;flex-wrap:wrap;
gap:.4rem .9rem;align-items:center;padding:.35rem .8rem;background:var(--surface);color:var(--muted);
border-top:1px solid var(--line);font-size:.85rem">
<span>Playing as <b style="color:var(--ink)">%(name)s</b></span>%(links)s</div>
"""


def page(title, body):
    return PAGE % {"title": html.escape(title), "body": body, "version": __version__}


def field(label, name, kind="text", value="", extra=""):
    return ('<label for="%s">%s</label><input id="%s" name="%s" type="%s" value="%s" %s>'
            % (name, label, name, name, kind, html.escape(value), extra))


def safe_next(value):
    """Only go back to a part of the games page (a #/... address), never another site."""
    value = value or ""
    return value if value.startswith("#/") and "\n" not in value and "\r" not in value else ""


# ------------------------------------------------------------ the handler


class Handler(HubHandler):
    server_version = "EdugameHub/" + __version__
    host = "standalone"
    data = None          # a DataFolder
    setup_token = None   # shown in the terminal until the admin password is set
    lock = threading.Lock()

    # ---- who is playing

    def identify(self):
        claims = self.signer.unsign(self.cookie("hub_admin"), max_age=ADMIN_COOKIE_SECONDS)
        if isinstance(claims, dict) and claims.get("admin") and claims.get("p") == self.data.password_changed():
            return ADMIN
        claims = self.signer.unsign(self.cookie("hub_player"))
        if isinstance(claims, dict) and isinstance(claims.get("n"), str):
            try:
                return learner(clean_name(claims["n"]))
            except ValueError:
                return None
        return None

    def csrf_token(self, player):
        return self.signer.sign({"csrf": player.id if player else ""})

    def check_post(self, path):
        # A POST must come from a page of this server: browsers send Origin with it.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and urlsplit(origin).netloc != host:
            raise PlatformError("That request came from another site.", "forbidden", 403)
        if path.startswith("/api/"):
            player = self.identify()
            expected = self.csrf_token(player)
            if not hmac.compare_digest(self.headers.get("X-CSRFToken", ""), expected):
                raise PlatformError("Reload the page and try again.", "csrf", 403)

    # ---- what the service needs to know

    def classes_for(self, player):
        return {EVERYONE: "Everyone"} if player.is_coach else {}

    def class_members(self, class_id):
        return None  # everyone

    def can_install(self, player):
        return player is ADMIN

    # ---- pages

    def cookie_header(self, name, value, max_age=None):
        parts = ["%s=%s" % (name, value), "Path=/", "HttpOnly", "SameSite=Lax"]
        if max_age is not None:
            parts.append("Max-Age=%d" % max_age)
        return "; ".join(parts)

    def index(self, player):
        if player is None:
            # The part after "#" never reaches the server, so the page passes it on itself.
            return self.send(200, page("Games", '<p>Choose a name to play: <a href="name">continue</a>.</p>'
                                       '<script>location.replace("name?next=" + encodeURIComponent(location.hash));</script>'),
                             "text/html; charset=utf-8")
        body = self.page_html(self.csrf_token(player), "name")
        if player is ADMIN:
            links = ('<form method="post" action="admin/sign-out" style="margin:0">'
                     '<button class="button quiet" type="submit">Sign out</button></form>')
        else:
            links = '<a href="name">Change name</a> <a href="admin">Administrator</a>'
        body = body.replace("</body>", HUB_BAR % {"name": html.escape(player.name), "links": links} + "</body>")
        self.send(200, body, "text/html; charset=utf-8", {"X-Content-Type-Options": "nosniff"})

    def route_extra(self, method, path, query, player):
        if path == "/name":
            return self.name_page(method, query, player) or True
        if path == "/admin":
            return self.admin_page(method, query) or True
        if path == "/admin/sign-out" and method == "POST":
            self.redirect("../", {"Set-Cookie": self.cookie_header("hub_admin", "", 0)})
            return True
        return False

    def name_page(self, method, query, player, problem=None, typed=None):
        if method == "POST":
            data = self.form()
            nxt = safe_next(data.get("next"))
            try:
                name = clean_name(data.get("name"))
            except ValueError as e:
                return self.name_page("GET", {"next": nxt}, player, str(e), data.get("name") or "")
            cookie = self.cookie_header("hub_player", self.signer.sign({"n": name}), 400 * 24 * 60 * 60)
            return self.redirect("./" + nxt, {"Set-Cookie": [cookie, self.cookie_header("hub_admin", "", 0)]})
        nxt = safe_next(query.get("next"))
        current = typed if typed is not None else (player.name if player is not None and player is not ADMIN else "")
        body = (
            "<h1>What's your name?</h1>"
            "<p>The games keep your results under this name. Use the same name next time to get them back.</p>"
            + ('<p class="err">%s</p>' % html.escape(problem) if problem else "")
            + '<form method="post" action="name">'
            + field("Your name", "name", value=current, extra='maxlength="%d" autocomplete="nickname" required autofocus' % NAME_MAX)
            + '<input type="hidden" name="next" value="%s">' % html.escape(nxt)
            + '<div class="row"><button class="button primary" type="submit">Play</button>'
            + ('<a href="./">Back to games</a>' if player is not None else "")
            + "</div></form>"
            "<p class=\"help\" style=\"margin-top:1.5rem\">Anyone who types the same name sees the same results, "
            "so choose one that's yours.</p>"
        )
        self.send(200, page("Choose a name", body), "text/html; charset=utf-8")

    def admin_page(self, method, query, problem=None):
        setting_up = not self.data.has_password()
        if method == "POST":
            data = self.form()
            if setting_up:
                if not self.setup_token or not hmac.compare_digest(data.get("token", ""), self.setup_token):
                    return self.admin_page("GET", {}, "That setup code isn't right. Use the link shown where the server started.")
                if data.get("password") != data.get("again"):
                    return self.admin_page("GET", {"setup": data.get("token", "")}, "The two passwords aren't the same.")
                try:
                    with self.lock:
                        self.data.set_password(data.get("password") or "")
                except ValueError as e:
                    return self.admin_page("GET", {"setup": data.get("token", "")}, str(e))
                Handler.setup_token = None
            elif not self.data.check_password(data.get("password") or ""):
                time.sleep(1)  # slows down guessing
                return self.admin_page("GET", {}, "That password isn't right.")
            token = self.signer.sign({"admin": 1, "t": int(time.time()), "p": self.data.password_changed()})
            return self.redirect("./", {"Set-Cookie": self.cookie_header("hub_admin", token, ADMIN_COOKIE_SECONDS)})
        err = '<p class="err">%s</p>' % html.escape(problem) if problem else ""
        if setting_up:
            token = query.get("setup", "")
            body = ("<h1>Set the administrator password</h1>"
                    "<p>The administrator can change game settings, set challenges, see everyone's results and install games.</p>"
                    + err + '<form method="post" action="admin">'
                    + '<input type="hidden" name="token" value="%s">' % html.escape(token)
                    + field("Password (at least %d characters)" % PASSWORD_MIN, "password", "password",
                            extra='minlength="%d" autocomplete="new-password" required' % PASSWORD_MIN)
                    + field("The same password again", "again", "password", extra='autocomplete="new-password" required')
                    + '<div class="row"><button class="button primary" type="submit">Set the password</button></div></form>')
            if not token:
                body = ("<h1>Set the administrator password</h1>" + err +
                        "<p>Open the setup link shown where the server started, or run "
                        "<code>edugame-hub set-password</code> on the server.</p><p><a href=\"./\">Back to games</a></p>")
        else:
            body = ("<h1>Administrator</h1>" + err + '<form method="post" action="admin">'
                    + field("Password", "password", "password", extra='autocomplete="current-password" required autofocus')
                    + '<div class="row"><button class="button primary" type="submit">Sign in</button>'
                    + '<a href="./">Back to games</a></div></form>')
        self.send(200, page("Administrator", body), "text/html; charset=utf-8")


# ------------------------------------------------------------ commands


def make_server(data_path, host="0.0.0.0", port=8080, games=(), wikipedia=None, photos=None):
    """Set everything up and return the (not yet running) server."""
    data = DataFolder(data_path)
    os.environ["EDUGAME_HUB_HOME"] = data.path
    registry.USE_CHANNELS = False
    if games:
        os.environ["EDUGAME_HUB_PATH"] = os.pathsep.join(os.path.abspath(g) for g in games)
    if wikipedia:
        os.environ["EDUGAME_HUB_DATA_WIKIPEDIA"] = os.path.abspath(wikipedia)
    if photos:
        os.environ["EDUGAME_HUB_DATA_PHOTO_PACKS"] = os.path.abspath(photos)
    store = SQLiteStore(data.file("hub.sqlite3"))

    class ThisHandler(Handler):
        pass

    ThisHandler.data = data
    ThisHandler.store = store
    ThisHandler.service = GameService(store, monotonic=time.monotonic)
    ThisHandler.signer = Signer(data.secret())
    if not data.has_password():
        Handler.setup_token = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer((host, port), ThisHandler)
    server.daemon_threads = True
    return server


def local_addresses():
    found = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; this only picks the outgoing address
        found.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return found


def serve(args):
    server = make_server(args.data, args.host, args.port, args.games, args.wikipedia, args.photos)
    games = registry.discover(refresh=True)
    print("Edugame Hub %s (standalone). Data: %s" % (__version__, server.RequestHandlerClass.data.path))
    for g in games:
        print("  %s %s%s" % ("ok" if g.playable else "!!", g.title, "" if g.playable else ": " + " ".join(g.problems)))
    if not games:
        print("  No games yet. Install them on the Setup page once you've signed in as the administrator.")
    port = server.server_address[1]
    hosts = ["localhost"] + (local_addresses() if args.host in ("0.0.0.0", "") else [args.host])
    print("Open: " + "  ".join("http://%s:%d/" % (h, port) for h in hosts))
    if Handler.setup_token:
        print("Set the administrator password at: http://localhost:%d/admin?setup=%s" % (port, Handler.setup_token))
        print("(or stop the server and run: edugame-hub set-password --data %s)" % quote(args.data))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")


def set_password(args):
    data = DataFolder(args.data)
    password = getpass.getpass("New administrator password: ")
    if password != getpass.getpass("The same password again: "):
        sys.exit("The two passwords aren't the same. Nothing changed.")
    try:
        data.set_password(password)
    except ValueError as e:
        sys.exit(str(e))
    print("The administrator password is set. Anyone signed in as the administrator is signed out.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="edugame-hub", description="Edugame Hub on its own, without Kolibri.")
    parser.add_argument("--version", action="version", version="Edugame Hub %s" % __version__)
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("serve", help="run the games page")
    p.add_argument("games", nargs="*", help="extra folders of games (game folders or .zip files), for game makers")
    p.add_argument("--data", default=DEFAULT_DATA, help="where results and installed games are kept (default: %(default)s)")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--host", default="0.0.0.0", help="address to listen on (default: every network)")
    p.add_argument("--wikipedia", help="a Wikipedia .zim file for Wiki BLAZE (can also be chosen on the Setup page)")
    p.add_argument("--photos", help="a folder of photo packs for BeaconHunt")
    p.set_defaults(func=serve)
    p = sub.add_parser("set-password", help="set or change the administrator password")
    p.add_argument("--data", default=DEFAULT_DATA)
    p.set_defaults(func=set_password)
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
