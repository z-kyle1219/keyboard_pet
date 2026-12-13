#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "Build the macOS app on macOS. This script uses Apple's hdiutil." >&2
  exit 2
fi

python3 -m venv .venv-build
.venv-build/bin/pip install --upgrade pip pyinstaller
.venv-build/bin/pip install -r requirements.txt
.venv-build/bin/pyinstaller --noconfirm --clean packaging/keyboard-pet.spec

mkdir -p dist
hdiutil create -volname "Keyboard Pet" -srcfolder dist/KeyboardPet.app \
  -ov -format UDZO "dist/KeyboardPet-macOS-$(uname -m).dmg"
