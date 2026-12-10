#!/usr/bin/env bash
# Build everything for a release into dist/:
#   edugame_hub-<v>-py3-none-any.whl      the plugin
#   edugame_hub-<v>.tar.gz                source
#   games/*.zip                              the sample games and Wiki BLAZE, to install on the Setup page
#   edugame-hub-kolibri-<v>.tar.gz         the Kolibri plugin + libzim wheels (for Wiki BLAZE) for Raspberry Pi and PCs + install.sh
#   edugame-hub-standalone-<v>.tar.gz     the same wheels, to run without Kolibri, + an installer
#   SHA256SUMS
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="$(python -c 'import edugame_hub; print(edugame_hub.__version__)')"
rm -rf dist build
python -m build

edugame-hub-pack games/* --out-dir dist/games

BUNDLE="dist/edugame-hub-kolibri-$VERSION"
mkdir -p "$BUNDLE/wheels" "$BUNDLE/games"
cp dist/edugame_hub-"$VERSION"-py3-none-any.whl "$BUNDLE/wheels/"
cp dist/games/*.zip "$BUNDLE/games/"
cp install.sh "$BUNDLE/"
for py in 3.8 3.9 3.10 3.11 3.12 3.13; do
  abi="cp${py/./}"
  for arch in x86_64 aarch64; do
    pip download "libzim>=3.1" --only-binary=:all: --no-deps -d "$BUNDLE/wheels" \
      --python-version "$py" --implementation cp --abi "$abi" \
      --platform "manylinux_2_28_$arch" --platform "manylinux_2_17_$arch" --platform "manylinux2014_$arch" \
      >/dev/null 2>&1 && echo "libzim for Python $py $arch: ok" || echo "libzim for Python $py $arch: not available"
  done
done
cat > "$BUNDLE/README.txt" <<EOF
Edugame Hub $VERSION for Kolibri - offline installer

1. Copy this folder to the Kolibri server (for example on a USB stick).
2. In a terminal on the server, go into this folder and run:

     sudo ./install.sh

   It finds Kolibri, installs or updates the plugin from the wheels/ folder,
   updates the database, and restarts Kolibri.

3. The games/ folder has the sample games and Wiki BLAZE. Install them on
   the games page: open Games in Kolibri's menu, then Setup, and choose a
   .zip file. (Or copy the .zip files into Kolibri's games folder, shown at
   the end of the install.)

https://github.com/togetherings/edugame-hub
EOF
tar -czf "dist/edugame-hub-kolibri-$VERSION.tar.gz" -C dist "edugame-hub-kolibri-$VERSION"

# The same wheels and games, to run on their own without Kolibri.
SOLO="dist/edugame-hub-standalone-$VERSION"
mkdir -p "$SOLO"
cp -r "$BUNDLE/wheels" "$BUNDLE/games" "$SOLO/"
cp tools/install-standalone.sh "$SOLO/install.sh"
cp tools/edugame-hub.service.in "$SOLO/"
cat > "$SOLO/README.txt" <<EOF
Edugame Hub $VERSION on its own (without Kolibri)

1. Copy this folder to the computer that will run the games page (Linux,
   macOS or Windows with WSL; Python 3.8 or later).
2. In a terminal, go into this folder and run:

     ./install.sh

   It installs Edugame Hub into ~/edugame-hub (or --dir somewhere else).
3. Start it:

     ~/edugame-hub/venv/bin/edugame-hub serve --data ~/edugame-hub/data

   Players open http://<this computer>:8080/ and choose a name. The first
   start shows a link to set the administrator password, who can install
   games on the Setup page: the .zip files in games/ here, or any game made
   with Edugame Kit.

https://github.com/togetherings/edugame-hub
EOF
tar -czf "dist/edugame-hub-standalone-$VERSION.tar.gz" -C dist "edugame-hub-standalone-$VERSION"
rm -rf "$BUNDLE" "$SOLO"

(cd dist && sha256sum ./*.whl ./*.tar.gz games/*.zip > SHA256SUMS)
echo "Release files:"
ls -l dist dist/games
