#!/usr/bin/env bash
# Installs (or updates) Edugame Hub to run on its own, without Kolibri, from the
# wheels/ folder next to this script. No internet needed.
#
#   ./install.sh                 installs into ~/edugame-hub
#   ./install.sh --dir /opt/edugame-hub
#
# Then start it with:  <dir>/venv/bin/edugame-hub serve --data <dir>/data
# To start it with the computer, see edugame-hub.service in this folder.
set -euo pipefail
cd "$(dirname "$0")"

DIR="$HOME/edugame-hub"
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

PYTHON="$(command -v python3 || true)"
[ -n "$PYTHON" ] || { echo "Python 3.8 or later is needed (python3)." >&2; exit 1; }
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 8))' || { echo "Python 3.8 or later is needed." >&2; exit 1; }
ls wheels/edugame_hub-*.whl >/dev/null 2>&1 || { echo "No edugame_hub wheel in wheels/." >&2; exit 1; }

mkdir -p "$DIR"
if [ ! -x "$DIR/venv/bin/python" ]; then
  "$PYTHON" -m venv "$DIR/venv" || { echo "Couldn't make a virtual environment. On Debian or Ubuntu: sudo apt install python3-venv" >&2; exit 1; }
fi
PIP=("$DIR/venv/bin/python" -m pip install --no-index --find-links wheels --upgrade)
# libzim (for Wiki BLAZE) only has wheels for some computers: install without it if needed.
if "${PIP[@]}" "edugame-hub[wikipedia]" >/dev/null 2>&1; then
  echo "Installed Edugame Hub with Wiki BLAZE support."
else
  "${PIP[@]}" edugame-hub
  echo "Installed Edugame Hub. (Wiki BLAZE needs libzim, which isn't available for this computer here.)"
fi

sed -e "s#@DIR@#$DIR#g" -e "s#@USER@#$(id -un)#g" edugame-hub.service.in > "$DIR/edugame-hub.service"
echo
echo "Start it:   $DIR/venv/bin/edugame-hub serve --data $DIR/data"
echo "The first start shows a link to set the administrator password."
echo "To start it with the computer (systemd):"
echo "  sudo cp $DIR/edugame-hub.service /etc/systemd/system/ && sudo systemctl enable --now edugame-hub"
echo "  (then set the password with: $DIR/venv/bin/edugame-hub set-password --data $DIR/data)"
