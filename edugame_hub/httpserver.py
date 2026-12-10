"""The games page's API over Python's own HTTP server: shared by the preview server
(devserver.py) and the standalone server (standalone.py). No Django.

It answers the same addresses as views.py, so change both together. A subclass
says who is playing (``identify``), what the page looks like (``index``), which
classes there are, and who may install games.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

from . import __version__, install, platform_info, registry, views_common
from .service import FREE_PLAY, PlatformError

ASSETS = os.path.join(os.path.dirname(__file__), "assets")

#: Largest JSON request accepted (Smoke Signals drawings are the biggest).
MAX_JSON_BYTES = 4 * 1024 * 1024


def challenge_id(value):
    if value in (None, "", "free"):
        return FREE_PLAY
    try:
        return int(value)
    except (TypeError, ValueError):
        raise PlatformError("That challenge doesn't exist.", "not_found", 404)


class Signer(object):
    """Short signed tokens (HMAC-SHA256) for cookies and game links."""

    def __init__(self, secret):
        self.secret = secret

    def sign(self, payload):
        raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
        mac = hmac.new(self.secret, raw.encode(), hashlib.sha256).hexdigest()[:32]
        return raw + "." + mac

    def unsign(self, token, max_age=None):
        raw, _, mac = (token or "").rpartition(".")
        good = hmac.new(self.secret, raw.encode(), hashlib.sha256).hexdigest()[:32]
        if not raw or not hmac.compare_digest(mac, good):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        except ValueError:
            return None
        if max_age is not None and isinstance(data, dict) and time.time() - data.get("t", 0) > max_age:
            return None
        return data


class HubHandler(BaseHTTPRequestHandler):
    #: Set by the server that uses this handler.
    host = "preview"
    service = None
    store = None
    signer = None
    quiet = False

    # ------------------------------------------------------------ for subclasses

    def identify(self):
        """The Player making this request, or None if they haven't said who they are."""
        raise NotImplementedError

    def index(self, player):
        raise NotImplementedError

    def route_extra(self, method, path, query, player):
        """Other pages (signing in, choosing a name). Return True if handled."""
        return False

    def classes_for(self, player):
        """{class id: name} of the classes this player coaches."""
        return {}

    def class_members(self, class_id):
        """[(user id, name)] in a class, or None for no filter (everyone)."""
        return None

    def can_install(self, player):
        return False

    def check_post(self, path):
        """Refuse a POST that didn't come from the games page (raise PlatformError)."""

    # ------------------------------------------------------------ plumbing

    def log_message(self, fmt, *args):
        if not self.quiet:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send(self, status, body, ctype, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        for k, v in (headers or {}).items():
            if isinstance(v, (list, tuple)):
                for one in v:
                    self.send_header(k, one)
            else:
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, data, headers=None):
        self.send(status, json.dumps(data), "application/json", headers)

    def redirect(self, where, headers=None):
        self.send(303, "", "text/plain", dict({"Location": where}, **(headers or {})))

    def raw_body(self, limit):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise PlatformError("That's too much data for this server.", "too_big", 413)
        return self.rfile.read(length) if length else b""

    def body(self):
        raw = self.raw_body(MAX_JSON_BYTES) or b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            raise PlatformError("The request wasn't valid JSON.", "bad_request")
        if not isinstance(data, dict):
            raise PlatformError("The request wasn't a JSON object.", "bad_request")
        return data

    def form(self):
        """A posted HTML form, as {name: value}."""
        raw = self.raw_body(64 * 1024).decode("utf-8", "replace")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def chunks(self):
        left = int(self.headers.get("Content-Length") or 0)
        if left > install.MAX_UPLOAD_BYTES:
            raise PlatformError("That file is too big for this server.", "too_big", 413)
        while left > 0:
            chunk = self.rfile.read(min(install.CHUNK, left))
            if not chunk:
                break
            left -= len(chunk)
            yield chunk

    def cookie(self, name):
        from http.cookies import SimpleCookie

        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except Exception:
            return None
        return jar[name].value if name in jar else None

    def page_html(self, csrf, sign_in):
        with open(os.path.join(ASSETS, "index.html"), encoding="utf-8") as f:
            html = f.read()
        return (html.replace("{{CSRF_TOKEN}}", csrf).replace("{{VERSION}}", __version__)
                .replace("{{SIGN_IN}}", sign_in).replace("{{HOST}}", self.host))

    def do_GET(self):
        self.route("GET")

    def do_HEAD(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    # -------------------------------------------------------------- routes

    def route(self, method):
        url = urlsplit(self.path)
        path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            player = self.identify()
            if method == "POST":
                self.check_post(path)
            if self.route_extra(method, path, query, player):
                return
            if path == "/" and method == "GET":
                return self.index(player)
            if path == "/favicon.ico":
                return self.send(204, b"", "image/x-icon")
            if path.startswith("/assets/") and method == "GET":
                return self.asset(path[len("/assets/"):])
            if path.startswith("/play/") and method == "GET":
                return self.play(path[len("/play/"):])
            if path.startswith("/api/"):
                if player is None:
                    raise PlatformError("Sign in to play.", "signin", 401)
                return self.api(method, path[len("/api/"):], query, player)
        except PlatformError as e:
            extra = {"fields": e.fields} if e.fields else {}
            return self.json(e.status, dict({"error": e.code, "message": str(e)}, **extra))
        except install.InstallError as e:
            return self.json(400, {"error": "install_failed", "message": str(e)})
        self.send(404, "Not found", "text/plain")

    def asset(self, name):
        types = views_common.ASSET_TYPES
        if name not in types:
            return self.send(404, "Not found", "text/plain")
        with open(os.path.join(ASSETS, name), "rb") as f:
            self.send(200, f.read(), types[name])

    def play(self, rest):
        token, _, file_path = rest.partition("/")
        claims = self.signer.unsign(token)
        game = registry.get(claims.get("k")) if isinstance(claims, dict) else None
        if game is None or game.manifest is None or game.in_channel:
            return self.send(403, "This game link has expired. Go back and open the game again.", "text/plain")
        if file_path == views_common.SDK_PATH:
            with open(os.path.join(ASSETS, "sdk.js"), "rb") as f:
                found = (f.read(), "text/javascript")
        elif file_path.startswith(views_common.WIKI_PREFIX):
            found = views_common.wiki_file(self.service, game, file_path[len(views_common.WIKI_PREFIX):])
        elif file_path.startswith(views_common.PHOTO_PREFIX):
            found = views_common.photo_file(self.service, game, claims.get("u"), file_path[len(views_common.PHOTO_PREFIX):])
        else:
            found = game.source.read(file_path or game.manifest.entry)
        if found is None:
            return self.send(404, "Not found in this game: %s" % file_path, "text/plain")
        data, mimetype = found
        if mimetype.startswith("text/") and "charset" not in mimetype:
            mimetype += "; charset=utf-8"
        self.send(200, data, mimetype, views_common.game_file_headers())

    def game(self, key, playable=True):
        game = registry.get(key)
        if game is None or game.manifest is None:
            raise PlatformError("That game isn't on this device.", "not_found", 404)
        if playable and game.in_channel:
            raise PlatformError("This game is in a channel. Open it from Learn.", "in_channel", 409)
        if playable and not game.playable:
            raise PlatformError(" ".join(game.problems), "unplayable", 409)
        return game

    def class_users(self, player, class_id):
        if not class_id:
            return None
        if not player.can_manage(class_id) or class_id not in self.classes_for(player):
            raise PlatformError("You don't coach that class.", "forbidden", 403)
        return self.class_members(class_id)

    def csv(self, text):
        self.send(200, text, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="results.csv"'})

    def require(self, player, coach=False, admin=False, device_admin=False):
        if device_admin and not self.can_install(player):
            raise PlatformError("Only device administrators can do this.", "forbidden", 403)
        if admin and not player.is_admin:
            raise PlatformError("Only administrators can see this.", "forbidden", 403)
        if coach and not player.is_coach:
            raise PlatformError("Only coaches and administrators can do this.", "forbidden", 403)

    def api(self, method, path, query, player):
        get, post = method == "GET", method == "POST"
        service, store = self.service, self.store

        # ---- not about one game
        if path == "games" and get:
            return self.json(200, {
                "me": {"name": player.name, "role": player.role, "can_install": self.can_install(player)},
                "platform": platform_info(self.host),
                "server_time": service.now().isoformat(),
                "games": [views_common.card(service, g, player) for g in registry.discover()
                          if g.manifest is not None or player.is_admin],
            })
        if path == "classes" and get:
            self.require(player, coach=True)
            classes = {k: v for k, v in self.classes_for(player).items() if player.can_manage(k)}
            return self.json(200, {"classes": [{"id": k, "name": v} for k, v in classes.items()],
                                   "whole_facility": player.coach_class_ids is None})
        if path == "status" and get:
            self.require(player, admin=True)
            found = []
            for g in registry.discover(refresh=True):
                info = g.describe()
                if g.manifest is not None and g.origin == "installed":
                    info["previous_version"] = install.previous_version(g.manifest.id)
                    info["removable"] = True
                found.append(info)
            return self.json(200, {
                "platform": platform_info(self.host), "can_install": self.can_install(player),
                "games": found, "data_sources": registry.data_sources(),
                "data_sources_file": registry.data_sources_file(), "zim_files": registry.zim_candidates(),
                "photo_packs": registry.photo_packs_status(),
                "games_dir": registry.games_dir(), "local_dirs": registry.local_game_dirs(),
                "max_upload_mb": install.MAX_UPLOAD_BYTES // (1024 * 1024),
            })
        if path == "install" and post:
            self.require(player, device_admin=True)
            return self.json(201, install.install(install.save_upload(self.chunks())))
        if path == "data-sources" and post:
            self.require(player, device_admin=True)
            data = self.body()
            value = (data.get("path") or "").strip()
            problem = registry.check_data_source(data.get("name"), value)
            if problem:
                raise PlatformError(problem, "bad_request", 400, fields={"path": problem})
            registry.set_data_source(data.get("name"), value or None)
            return self.json(200, {"data_sources": registry.data_sources()})
        if path == "article-lists":
            self.require(player, coach=True)
            if post:
                return self.json(201, service.save_article_list(player, self.body()))
            return self.json(200, {"lists": service.article_lists(player.facility_id)})
        m = re.match(r"^article-lists/(\d+)(/delete)?$", path)
        if m:
            self.require(player, coach=True)
            list_id = int(m.group(1))
            if m.group(2) and post:
                return self.json(200, service.delete_article_list(player, list_id))
            if post:
                return self.json(200, service.save_article_list(player, self.body(), list_id))
            game = registry.get(query["game"]) if query.get("game") else None
            return self.json(200, service.article_list(player.facility_id, list_id, game))

        # ---- one game
        m = re.match(r"^games/([a-z]-[a-z0-9._-]{1,100})(/.*)?$", path)
        if not m:
            raise PlatformError("Not found.", "not_found", 404)
        key, rest = m.group(1), (m.group(2) or "")
        cid = challenge_id(query.get("challenge"))
        if rest == "" and get:
            game = self.game(key)
            payload = views_common.session(service, game, player, cid, language=query.get("lang") or "en", host=self.host)
            payload["play_url"] = "play/%s/" % self.signer.sign({"k": game.key, "u": player.id})
            return self.json(200, payload)
        if rest == "/icon":
            data, ctype = views_common.icon(self.game(key, playable=False))
            return self.send(200, data, ctype)
        if rest == "/attempts" and post:
            data = self.body()
            return self.json(201, service.start(self.game(key), player, challenge_id(data.get("challenge")),
                                                resume=bool(data.get("resume", True)), board=data.get("board") or ""))
        m = re.match(r"^/attempts/(\d+)/(moves|finish|abandon)$", rest)
        if m and post:
            attempt_id, action = int(m.group(1)), m.group(2)
            game, data = self.game(key, playable=action != "abandon"), self.body()
            if action == "moves":
                return self.json(200, service.move(game, player, attempt_id, data.get("type"), data.get("data")))
            if action == "finish":
                return self.json(200, service.finish(game, player, attempt_id, data))
            return self.json(200, service.abandon(game, player, attempt_id))
        if rest == "/state":
            game = self.game(key)
            if post:
                return self.json(200, service.set_state(game, player, self.body().get("data")))
            return self.json(200, {"data": service.get_state(game, player)})
        if rest == "/scoreboard" and get:
            users = self.class_users(player, query.get("class")) if player.is_coach else None
            ids = {u for u, _ in users} if users else None
            return self.json(200, service.scoreboard(self.game(key, playable=False), player, cid, user_ids=ids,
                                                     board=query.get("board")))
        if rest == "/mine" and get:
            return self.json(200, {"attempts": service.my_attempts(self.game(key, playable=False), player, cid)})
        if rest == "/boards" and get:
            users = self.class_users(player, query.get("class")) if player.is_coach else None
            ids = {u for u, _ in users} if users else None
            data = service.channel_scoreboards(self.game(key, playable=False), player, user_ids=ids)
            if query.get("format") == "csv":
                self.require(player, coach=True)
                return self.csv(views_common.scoreboards_csv(data))
            return self.json(200, data)

        # ---- coaches
        self.require(player, coach=True)
        game = self.game(key, playable=False)
        if rest == "/settings":
            if post:
                data = self.body()
                service.save_settings(game, player.facility_id, data.get("platform"), data.get("game"), player.id)
            p, g = service.settings(game, player.facility_id)
            return self.json(200, {"schema": service.schema(game, player.facility_id), "values": {"platform": p, "game": g}})
        if rest == "/results" and get:
            class_id = query.get("class")
            if cid is not FREE_PLAY:
                c = store.challenge_get(cid)
                class_id = c.class_id if c else class_id
            data = service.coach_results(game, player, cid, self.class_users(player, class_id), board=query.get("board"))
            if query.get("format") == "csv":
                return self.csv(views_common.results_csv(data))
            return self.json(200, data)
        m = re.match(r"^/results/([0-9a-f]{32})/reset$", rest)
        if m and post:
            return self.json(200, service.reset(game, player.facility_id, m.group(1), challenge_id(self.body().get("challenge"))))
        classes = {k: v for k, v in self.classes_for(player).items() if player.can_manage(k)}
        if rest == "/challenges":
            if post:
                return self.json(201, service.save_challenge(game, player, self.body(), classes))
            return self.json(200, {
                "challenges": [c for c in service.challenges_for(game, player, include_old=True) if c["can_manage"]],
                "schema": service.schema(game, player.facility_id)["game"],
                "classes": [{"id": k, "name": v} for k, v in classes.items()],
            })
        m = re.match(r"^/challenges/(\d+)/(open|close)$", rest)
        if m and post:
            return self.json(200, service.open_or_close_challenge(game, player, int(m.group(1)), m.group(2)))
        m = re.match(r"^/challenges/(\d+)(/delete)?$", rest)
        if m and post:
            if m.group(2):
                return self.json(200, service.delete_challenge(game, player, int(m.group(1))))
            return self.json(200, service.save_challenge(game, player, self.body(), classes, int(m.group(1))))
        if rest == "/articles" and get:
            found = service.suggest_articles(game, player.facility_id, query.get("q", "")[:100], query.get("list"))
            return self.json(200, {"articles": found})

        # ---- device administrators
        if rest in ("/remove", "/restore") and post:
            self.require(player, device_admin=True)
            if rest == "/remove":
                return self.json(200, install.remove(game.manifest.id))
            return self.json(200, install.restore_previous(game.manifest.id))
        raise PlatformError("Not found.", "not_found", 404)
