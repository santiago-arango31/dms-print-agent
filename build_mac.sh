#!/usr/bin/env bash
# Build the WMS Print Agent as a macOS .app bundle.
# Output: dist/WMS Print Agent.app
set -euo pipefail

cd "$(dirname "$0")"

if [ ! -d venv ]; then
  echo "→ Creating virtualenv"
  python3 -m venv venv
fi

source venv/bin/activate

echo "→ Installing build dependencies"
pip install --upgrade pip >/dev/null
pip install -r requirements-build.txt

echo "→ Cleaning previous build"
rm -rf build dist

echo "→ Running PyInstaller"
pyinstaller agent.spec --noconfirm

echo ""
echo "✓ Build complete"
echo "  App: dist/WMS Print Agent.app"
echo ""
echo "Siguiente paso: empaquetar como ZIP para distribución"
echo "  cd dist && zip -r -y \"WMS Print Agent.zip\" \"WMS Print Agent.app\""
