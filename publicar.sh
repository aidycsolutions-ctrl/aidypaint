#!/usr/bin/env bash
# Crea en GitHub la release de la versión actual, con el .deb y el .tar.gz.
# El código ya tiene que estar en main de github.com/aidycsolutions-ctrl/aidypaint.
#
#   ./publicar.sh -m "Qué cambió"
#   ./publicar.sh -m "…" --ensayo     # construye los paquetes, sin publicar nada
#
# Para una release nueva, sube antes __version__ en aidypaint/__init__.py.
set -euo pipefail

REPO="aidycsolutions-ctrl/aidypaint"
ROOT="$(cd "$(dirname "$0")" && pwd)"
DRY=0
MESSAGE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    -m) MESSAGE="${2:?falta el texto de -m}"; shift ;;
    --ensayo) DRY=1 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "Opción desconocida: $1" >&2; exit 2 ;;
  esac
  shift
done
[[ -n "$MESSAGE" ]] || { echo 'Di qué cambió: -m "…"' >&2; exit 2; }

VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/aidypaint/__init__.py")"
[[ -n "$VERSION" ]] || { echo "No encontré __version__." >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
if [[ "$DRY" == 1 ]]; then
  OUT="$WORK/dist" "$ROOT/build-dist.sh"
  echo "Ensayo: no se publicó nada (versión $VERSION)."
  exit 0
fi

# Los paquetes deben salir justo de lo que está publicado en main.
git -C "$ROOT" fetch -q origin main
if [[ -n "$(git -C "$ROOT" status --porcelain)" \
   || "$(git -C "$ROOT" rev-parse HEAD)" != "$(git -C "$ROOT" rev-parse FETCH_HEAD)" ]]; then
  echo "Esta copia no es igual a main de GitHub: sube tus cambios o ponte al día antes." >&2
  exit 1
fi
if gh release view "v${VERSION}" --repo "$REPO" >/dev/null 2>&1; then
  echo "La release v${VERSION} ya existe: queda sin cambios. Para otra, sube __version__."
  exit 0
fi

OUT="$WORK/dist" "$ROOT/build-dist.sh" >/dev/null
NOTES="$MESSAGE

**Instalar o actualizar (cualquier Linux):**
\`\`\`bash
curl -fsSL https://raw.githubusercontent.com/${REPO}/main/install.sh | bash
\`\`\`
**Debian / Ubuntu / Mint:** descarga \`aidypaint_${VERSION}_all.deb\` y ejecuta \`sudo apt install ./aidypaint_${VERSION}_all.deb\`.
**Otros Linux:** descarga \`aidypaint-${VERSION}.tar.gz\`, descomprímelo y ejecuta \`./install.sh\`."
gh release create "v${VERSION}" --repo "$REPO" --target "$(git -C "$ROOT" rev-parse HEAD)" \
  --title "AidyCPaint ${VERSION}" --notes "$NOTES" \
  "$WORK/dist/aidypaint_${VERSION}_all.deb" "$WORK/dist/aidypaint-${VERSION}.tar.gz"
