# Edugame Hub on its own (without Kolibri)

The standalone server runs the same games page, scoreboards, challenges and Server Games as the
Kolibri plugin, on any computer with Python 3.8 or later. It's for places without Kolibri: a
classroom laptop, a Raspberry Pi, or a server on a local network.

## How it differs from Kolibri

| | In Kolibri | Standalone |
|---|---|---|
| Who's playing | Kolibri accounts | A nickname each player types. The same name gets the same results back, so anyone who types a name sees that name's results. |
| Coaches and administrators | Kolibri's coaches and device administrators | One administrator password, for settings, challenges, results, resets and installing games |
| Classes | Kolibri's classes | One group: everyone. Challenges are for everyone who plays here. |
| Saved and Scored Games | Through Kolibri Studio channels (scoreboards for games played in Learn) | Installed on the Setup page and played on the games page |
| Games tell where they run | `platform.host` is `"kolibri"` | `platform.host` is `"standalone"` |

## Install

Download `edugame-hub-standalone-<version>.tar.gz` from the
[latest release](https://github.com/togetherings/edugame-hub/releases/latest), copy it to the
computer, and run:

```bash
tar xzf edugame-hub-standalone-*.tar.gz
cd edugame-hub-standalone-*
./install.sh                     # installs into ~/edugame-hub (or: ./install.sh --dir /opt/edugame-hub)
~/edugame-hub/venv/bin/edugame-hub serve --data ~/edugame-hub/data
```

With internet, `pip install "edugame-hub[wikipedia] @ git+https://github.com/togetherings/edugame-hub"`
works too.

The first start prints a link like `http://localhost:8080/admin?setup=...`: open it to set the
administrator password. (Or stop the server and run `edugame-hub set-password --data <data folder>`,
which also changes it later and signs the administrator out everywhere.) Players open
`http://<this computer>:8080/` and choose a name.

To start it with the computer, the installer writes a systemd unit to `<dir>/edugame-hub.service`:

```bash
sudo cp ~/edugame-hub/edugame-hub.service /etc/systemd/system/
sudo systemctl enable --now edugame-hub
```

## Options

```
edugame-hub serve [GAME_FOLDERS...] [--data DIR] [--port 8080] [--host 0.0.0.0]
                  [--wikipedia FILE.zim] [--photos FOLDER]
edugame-hub set-password [--data DIR]
```

- `--data`: where everything is kept (default `~/.edugame-hub`): `hub.sqlite3` (results, saved
  data, challenges, Smoke Signals rooms), `secret.key` (signs cookies and game links: keep it
  private), `admin.json` (the password, hashed), `games/` (games installed on the Setup page) and
  `data-sources.json`. Back up this folder to keep everyone's results.
- `GAME_FOLDERS`: extra folders of games, for game makers trying their games.
- `--wikipedia` and `--photos`: the Wikipedia file for Wiki BLAZE and BeaconHunt's photo packs.
  Both can also be chosen on the Setup page.
- `--host 127.0.0.1` keeps it to this computer.

## Safety

- It speaks plain HTTP. On a shared network, put it behind a web server that adds HTTPS (like
  the nginx or Apache already on Internet-in-a-Box), or keep it on a network you trust.
- Nicknames have no passwords: they're for convenience, not privacy. Don't use it where players'
  results need to be private from each other.
- Game links are signed, and requests that change anything need the page's token and must come
  from the page itself.
