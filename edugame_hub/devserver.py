"""
Preview server for game authors: runs the real games page, SDK and game rules
without Kolibri, with pretend users and everything kept in memory. Only uses
the standard library. It answers the same addresses as views.py, so change
both together.

    edugame-hub-preview path/to/games-folder [--port 8765]
        [--wikipedia examples/tiny-wiki]            (or a Wikipedia .zim file)
        [--photos path/to/photo-packs]              (photo packs for BeaconHunt)
        [--channel examples/channel-games/preview.json]

Then open http://127.0.0.1:8765/ and switch between pretend learners, a coach
and an administrator with the bar at the bottom of the page.

* Game folders (or .zip files) in the folders you name are installed games (any type).
* ``--wikipedia`` chooses the Wikipedia data for Wiki BLAZE.
* ``--channel`` adds Scored Games in channels, with pretend saved data, as if learners
  had played them in Learn.
"""
import argparse
import json
import os
import secrets
import sys
import tempfile
import time
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import __version__, registry
from .httpserver import HubHandler, Signer
from .service import GameService, MemoryStore, Player
from .sources import open_source

FACILITY = "f" * 32
CLASS_ID = "e" * 32
CLASSES = {CLASS_ID: "Class A"}
USERS = {
    "amina": Player("a" * 32, "Amina Learner", FACILITY, class_ids={CLASS_ID}),
    "ben": Player("b" * 32, "Ben Learner", FACILITY, class_ids={CLASS_ID}),
    "coach": Player("c" * 32, "Ms Coach", FACILITY, is_coach=True, coach_class_ids={CLASS_ID}),
    "admin": Player("d" * 32, "Device Admin", FACILITY, is_admin=True, coach_class_ids=None),
}
CLASS_MEMBERS = ["amina", "ben"]

store = MemoryStore()
service = GameService(store, monotonic=time.monotonic)


def load_channel(path):
    """Add the channel game resources and pretend saved data described in a JSON file."""
    with open(path, encoding="utf-8") as f:
        spec = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    for r in spec.get("resources", []):
        content = {k: r[k] for k in ("content_id", "node_id", "title")}
        content["channel_id"] = r.get("channel_id", "0" * 32)
        registry.PREVIEW_CHANNEL.append((open_source(os.path.join(base, r["source"])), content))
    for save in spec.get("saves", []):
        data = save["suspend_data"]
        state = {"SCORM": {"cmi": {"suspend_data": data if isinstance(data, str) else json.dumps(data)}}}
        store.add_channel_save(USERS[save["user"]], save["content_id"], state)


SWITCHER = """
<div style="position:fixed;left:0;right:0;bottom:0;z-index:50;display:flex;flex-wrap:wrap;gap:.4rem .9rem;
align-items:center;padding:.4rem .8rem;background:#222;color:#eee;font:13px system-ui,sans-serif">
<b>Preview server</b><span>Playing as %(name)s.</span><span>Switch to:</span>%(links)s
<span style="opacity:.7">Nothing is saved when this server stops.</span></div>
"""


class Handler(HubHandler):
    server_version = "EdugameHubPreview/" + __version__
    host = "preview"
    service = service
    store = store
    signer = Signer(secrets.token_bytes(32))

    @property
    def quiet(self):
        # Read on every request: tools like the kit's games-page test set it after importing this module.
        return os.environ.get("EDUGAME_HUB_DEV_QUIET") == "1"

    def who(self):
        query = parse_qs(urlsplit(self.path).query)
        if "as" in query and query["as"][0] in USERS:
            return query["as"][0], True
        name = self.cookie("hub_as") or "amina"
        return (name if name in USERS else "amina"), False

    def identify(self):
        name, _ = self.who()
        return USERS[name]

    def index(self, player):
        name, from_query = self.who()
        html = self.page_html("preview", "/")
        links = " ".join(
            '<a style="color:#9cf" href="/?as=%s">%s</a>' % (k, USERS[k].name) for k in USERS if k != name
        )
        html = html.replace("</body>", SWITCHER % {"name": USERS[name].name, "links": links} + "</body>")
        headers = {"Set-Cookie": "hub_as=%s; Path=/; SameSite=Lax" % name} if from_query else {}
        self.send(200, html, "text/html; charset=utf-8", headers)

    def classes_for(self, player):
        return CLASSES

    def class_members(self, class_id):
        return [(USERS[k].id, USERS[k].name) for k in CLASS_MEMBERS]

    def can_install(self, player):
        return player is USERS["admin"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview Edugame Hub without Kolibri.")
    parser.add_argument("folders", nargs="*", help="Folders containing games (game folders or .zip files).")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--wikipedia", help="A Wikipedia .zim file (or a folder like examples/tiny-wiki) for Wiki BLAZE.")
    parser.add_argument("--channel", help="JSON file with channel game resources and pretend saved data.")
    parser.add_argument("--photos", help="A folder of photo packs for BeaconHunt.")
    args = parser.parse_args(argv)
    if args.folders:
        os.environ["EDUGAME_HUB_PATH"] = os.pathsep.join(os.path.abspath(f) for f in args.folders)
    # Games installed through the Setup page go into a temporary folder.
    os.environ.setdefault("KOLIBRI_HOME", tempfile.mkdtemp(prefix="edugame-hub-preview-"))
    if args.wikipedia:
        os.environ["EDUGAME_HUB_DATA_WIKIPEDIA"] = os.path.abspath(args.wikipedia)
    if args.photos:
        os.environ["EDUGAME_HUB_DATA_PHOTO_PACKS"] = os.path.abspath(args.photos)
    if args.channel:
        load_channel(args.channel)
    games = registry.discover(refresh=True)
    print("Edugame Hub preview %s" % __version__)
    for g in games:
        print("  %s %s%s" % ("ok" if g.playable else "!!", g.title, "" if g.playable else ": " + " ".join(g.problems)))
    if not games:
        print("  No games found. Pass a folder that contains game folders or .zip files.")
    print("Open http://%s:%d/" % (args.host, args.port))
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
