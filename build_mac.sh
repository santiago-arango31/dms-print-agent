#!/usr/bin/env bash
# Construye el agente de impresión como paquete .app de macOS.
#
# Salida: dist/WMS Print Agent.app  (+ el ZIP de distribución)
#
# Sobre la firma: sin identidad de desarrollador, macOS bloquea la primera
# apertura y hay que enseñarle al operario a hacer clic derecho → Abrir. Es
# decir, hay que enseñarle a saltarse una advertencia de seguridad. Con
# certificado eso desaparece. El trámite es externo; el guion ya lo aplica en
# cuanto exista:
#
#   WMS_AGENT_SIGN_ID="Developer ID Application: … (TEAMID)" \
#   WMS_AGENT_NOTARY_PROFILE=cet-notary ./build_mac.sh
set -euo pipefail

cd "$(dirname "$0")"

VERSION="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' agent.py)"
echo "→ Agente versión ${VERSION}"

if [ ! -d venv ]; then
  echo "→ Creando entorno virtual"
  python3 -m venv venv
fi
source venv/bin/activate

echo "→ Instalando dependencias de compilación"
pip install --upgrade pip >/dev/null
pip install -r requirements-build.txt

echo "→ Limpiando compilación anterior"
rm -rf build dist

echo "→ PyInstaller"
pyinstaller agent.spec --noconfirm

APP="dist/WMS Print Agent.app"
[ -d "$APP" ] || { echo "PyInstaller no produjo $APP" >&2; exit 1; }

if [ -n "${WMS_AGENT_SIGN_ID:-}" ]; then
  echo "→ Firmando"
  codesign --force --deep --options runtime --timestamp \
           --sign "$WMS_AGENT_SIGN_ID" "$APP"
  codesign --verify --strict --verbose=2 "$APP"
else
  echo "⚠️  Sin WMS_AGENT_SIGN_ID: la app sale SIN FIRMAR y macOS bloqueará la"
  echo "    primera apertura (clic derecho → Abrir)."
fi

ZIP="dist/CET-Agente-macOS-${VERSION}.zip"
echo "→ Empaquetando ${ZIP}"
( cd dist && zip -q -r -y "$(basename "$ZIP")" "WMS Print Agent.app" )

if [ -n "${WMS_AGENT_NOTARY_PROFILE:-}" ] && [ -n "${WMS_AGENT_SIGN_ID:-}" ]; then
  echo "→ Notarizando (puede tardar minutos)"
  xcrun notarytool submit "$ZIP" --keychain-profile "$WMS_AGENT_NOTARY_PROFILE" --wait
  xcrun stapler staple "$APP"
  ( cd dist && rm -f "$(basename "$ZIP")" && zip -q -r -y "$(basename "$ZIP")" "WMS Print Agent.app" )
fi

echo ""
echo "✓ Listo: ${ZIP}"
