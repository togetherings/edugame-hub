"""The service's store for the standalone server: one SQLite file, standard library only.

Every row keeps its fields as JSON (dates marked so they come back as dates),
with copies of the fields that are searched on in their own columns. Rows come
back as plain records, like the memory store's, and are written back when the
service saves them, like Django's. One lock keeps it simple and safe: the
standalone server is for one school or group, not thousands of players.
"""
import json
import sqlite3
import threading
from datetime import datetime

from .service import MemoryRecord, Store

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (
  game_key TEXT NOT NULL, facility_id TEXT NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY (game_key, facility_id));
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY, game_key TEXT NOT NULL, facility_id TEXT NOT NULL, challenge_id INTEGER,
  user_id TEXT NOT NULL, number INTEGER NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_game ON attempts (game_key, facility_id, challenge_id, user_id);
CREATE TABLE IF NOT EXISTS player_state (
  game_key TEXT NOT NULL, user_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (game_key, user_id));
CREATE TABLE IF NOT EXISTS challenges (
  id INTEGER PRIMARY KEY, game_key TEXT NOT NULL, facility_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS article_lists (
  id INTEGER PRIMARY KEY, facility_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rooms (
  id INTEGER PRIMARY KEY, game_key TEXT NOT NULL, facility_id TEXT NOT NULL, challenge_id INTEGER,
  status TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS room_entries (
  id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL, chain INTEGER NOT NULL, step INTEGER NOT NULL,
  data TEXT NOT NULL, UNIQUE (room_id, chain, step));
"""


def _encode(value):
    if isinstance(value, datetime):
        return {"$dt": value.isoformat()}
    if isinstance(value, set):
        return sorted(value)
    raise TypeError("Can't store %r" % (value,))


def _decode(obj):
    if len(obj) == 1 and "$dt" in obj:
        return datetime.fromisoformat(obj["$dt"])
    return obj


def dumps(fields):
    return json.dumps(fields, default=_encode, separators=(",", ":"))


def loads(text):
    return json.loads(text, object_hook=_decode)


def _fields(record):
    return {k: v for k, v in record.__dict__.items() if k != "id"}


class SQLiteStore(Store):
    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))

    def close(self):
        with self._lock:
            self._db.close()

    # ------------------------------------------------------------ helpers

    def _rows(self, sql, args=()):
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _run(self, sql, args=()):
        with self._lock:
            return self._db.execute(sql, args)

    @staticmethod
    def _record(row_id, data):
        return MemoryRecord(id=row_id, **loads(data))

    def _insert(self, sql, args, fields):
        with self._lock:
            cur = self._db.execute(sql, args + (dumps(fields),))
            return MemoryRecord(id=cur.lastrowid, **fields)

    # ------------------------------------------------------------ settings

    def settings_get(self, game_key, facility_id):
        rows = self._rows("SELECT data FROM settings WHERE game_key=? AND facility_id=?", (game_key, facility_id))
        return loads(rows[0][0]) if rows else None

    def settings_set(self, game_key, facility_id, platform, game, by_user_id):
        self._run("INSERT OR REPLACE INTO settings VALUES (?, ?, ?)",
                  (game_key, facility_id, dumps({"platform": platform, "game": game})))

    # ------------------------------------------------------------ attempts

    def attempts(self, game_key, facility_id, challenge_id, user_id=None):
        sql = "SELECT id, data FROM attempts WHERE game_key=? AND facility_id=? AND challenge_id IS ?"
        args = (game_key, facility_id, challenge_id)
        if user_id is not None:
            sql, args = sql + " AND user_id=?", args + (user_id,)
        return [self._record(i, d) for i, d in self._rows(sql + " ORDER BY number, id", args)]

    def attempt_get(self, attempt_id):
        try:
            rows = self._rows("SELECT id, data FROM attempts WHERE id=?", (int(attempt_id),))
        except (TypeError, ValueError):
            return None
        return self._record(*rows[0]) if rows else None

    def attempt_create(self, **fields):
        fields = dict(MemoryRecord(**fields).__dict__)
        return self._insert(
            "INSERT INTO attempts (game_key, facility_id, challenge_id, user_id, number, data) VALUES (?, ?, ?, ?, ?, ?)",
            (fields["game_key"], fields["facility_id"], fields.get("challenge_id"), fields["user_id"], fields["number"]),
            fields)

    def attempt_save(self, attempt):
        self._run("UPDATE attempts SET number=?, data=? WHERE id=?", (attempt.number, dumps(_fields(attempt)), attempt.id))

    def attempts_void(self, game_key, facility_id, challenge_id, user_id):
        with self._lock:
            for a in self.attempts(game_key, facility_id, challenge_id, user_id):
                a.voided = True
                if a.status == "started":
                    a.status = "abandoned"
                self.attempt_save(a)

    # ------------------------------------------------------------ saved data

    def state_get(self, game_key, user_id):
        rows = self._rows("SELECT data FROM player_state WHERE game_key=? AND user_id=?", (game_key, user_id))
        return loads(rows[0][0]) if rows else None

    def state_set(self, game_key, user_id, data):
        self._run("INSERT OR REPLACE INTO player_state VALUES (?, ?, ?)", (game_key, user_id, dumps(data)))

    # ------------------------------------------------------------ challenges

    def challenges(self, facility_id, game_key=None):
        sql, args = "SELECT id, data FROM challenges WHERE facility_id=?", (facility_id,)
        if game_key is not None:
            sql, args = sql + " AND game_key=?", args + (game_key,)
        found = [self._record(i, d) for i, d in self._rows(sql, args)]
        # Like the Django store: by opening time (challenges without one first), then id.
        return sorted(found, key=lambda c: (getattr(c, "opens_at", None) is not None,
                                            getattr(c, "opens_at", None) or datetime.min, c.id))

    def challenge_get(self, challenge_id):
        try:
            rows = self._rows("SELECT id, data FROM challenges WHERE id=?", (int(challenge_id),))
        except (TypeError, ValueError):
            return None
        return self._record(*rows[0]) if rows else None

    def challenge_create(self, **fields):
        return self._insert("INSERT INTO challenges (game_key, facility_id, data) VALUES (?, ?, ?)",
                            (fields["game_key"], fields["facility_id"]), dict(MemoryRecord(**fields).__dict__))

    def challenge_save(self, challenge):
        self._run("UPDATE challenges SET data=? WHERE id=?", (dumps(_fields(challenge)), challenge.id))

    def challenge_delete(self, challenge):
        self._run("DELETE FROM challenges WHERE id=?", (challenge.id,))

    def challenge_set_best(self, challenge_id, best):
        with self._lock:
            c = self.challenge_get(challenge_id)
            if c is not None:
                c.best = best
                self.challenge_save(c)

    # ------------------------------------------------------------ Wiki BLAZE article lists

    def article_lists(self, facility_id):
        found = [self._record(i, d) for i, d in self._rows("SELECT id, data FROM article_lists WHERE facility_id=?", (facility_id,))]
        return sorted(found, key=lambda x: x.name.lower())

    def article_list_get(self, list_id):
        try:
            rows = self._rows("SELECT id, data FROM article_lists WHERE id=?", (int(list_id),))
        except (TypeError, ValueError):
            return None
        return self._record(*rows[0]) if rows else None

    def article_list_create(self, **fields):
        return self._insert("INSERT INTO article_lists (facility_id, data) VALUES (?, ?)",
                            (fields["facility_id"],), dict(MemoryRecord(**fields).__dict__))

    def article_list_save(self, article_list):
        self._run("UPDATE article_lists SET data=? WHERE id=?", (dumps(_fields(article_list)), article_list.id))

    def article_list_delete(self, article_list):
        self._run("DELETE FROM article_lists WHERE id=?", (article_list.id,))

    # ------------------------------------------------------------ Smoke Signals rooms

    def rooms(self, game_key, facility_id, challenge_id, statuses):
        statuses = list(statuses)
        rows = self._rows(
            "SELECT id, data FROM rooms WHERE game_key=? AND facility_id=? AND challenge_id IS ? AND status IN (%s) ORDER BY id"
            % ",".join("?" * len(statuses)), (game_key, facility_id, challenge_id) + tuple(statuses))
        return [self._record(i, d) for i, d in rows]

    def room_codes(self, facility_id):
        rows = self._rows("SELECT data FROM rooms WHERE facility_id=? AND status IN ('lobby', 'playing')", (facility_id,))
        return {loads(d)["code"] for (d,) in rows}

    def room_get(self, room_id):
        try:
            rows = self._rows("SELECT id, data FROM rooms WHERE id=?", (int(room_id),))
        except (TypeError, ValueError):
            return None
        return self._record(*rows[0]) if rows else None

    def room_create(self, **fields):
        fields = dict(MemoryRecord(**fields).__dict__)
        return self._insert(
            "INSERT INTO rooms (game_key, facility_id, challenge_id, status, version, data) VALUES (?, ?, ?, ?, ?, ?)",
            (fields["game_key"], fields["facility_id"], fields.get("challenge_id"), fields["status"], fields["version"]),
            fields)

    def room_save(self, room):
        # Only matches the version that was read: if another request saved the
        # room in between, nothing changes and the caller tries again.
        with self._lock:
            new = dict(_fields(room), version=room.version + 1)
            cur = self._db.execute("UPDATE rooms SET status=?, version=?, data=? WHERE id=? AND version=?",
                                   (room.status, room.version + 1, dumps(new), room.id, room.version))
            if cur.rowcount != 1:
                return False
            room.version += 1
            return True

    def room_entries(self, room_id, chain=None, step=None):
        sql, args = "SELECT id, data FROM room_entries WHERE room_id=?", (room_id,)
        if chain is not None:
            sql, args = sql + " AND chain=?", args + (chain,)
        if step is not None:
            sql, args = sql + " AND step=?", args + (step,)
        return [self._record(i, d) for i, d in self._rows(sql + " ORDER BY id", args)]

    def room_handed_in(self, room_id, step):
        return {c for (c,) in self._rows("SELECT chain FROM room_entries WHERE room_id=? AND step=?", (room_id, step))}

    def room_entry_add(self, **fields):
        try:
            self._run("INSERT INTO room_entries (room_id, chain, step, data) VALUES (?, ?, ?, ?)",
                      (fields["room_id"], fields["chain"], fields["step"], dumps(fields)))
        except sqlite3.IntegrityError:
            return False  # this chain already has a hand-in for this step
        return True

    def rooms_delete_before(self, when):
        with self._lock:
            old = [i for i, d in self._db.execute("SELECT id, data FROM rooms").fetchall() if loads(d)["updated_at"] < when]
            for i in old:
                self._db.execute("DELETE FROM room_entries WHERE room_id=?", (i,))
                self._db.execute("DELETE FROM rooms WHERE id=?", (i,))

    # ------------------------------------------------------------ games in channels

    def channel_saves(self, content_ids, facility_id, user_id=None):
        return []  # there are no Kolibri channels outside Kolibri
