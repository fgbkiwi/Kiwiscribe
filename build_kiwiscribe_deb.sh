#!/usr/bin/env bash
# ============================================================
# Build script: Kiwiscribe (pacote .deb) com version bump
# e publicacao da Release no GitHub.
#
# Gera um instalador Debian para Pop!_OS e Ubuntu, no mesmo
# papel do build_installer.bat no Windows. O .deb leva um
# CPython proprio (via uv) e as dependencias, porque o Python
# do sistema no Pop!_OS 24.04 / Ubuntu 24.04 e 3.12 e o
# projeto exige 3.13.
#
# O pacote acompanha a arquitetura da maquina que o gera
# (amd64 ou arm64) e as wheels manylinux_2_35, para rodar em
# Pop!_OS / Ubuntu 22.04 ou mais novo. Se essa pinagem nao
# existir, o script cai para a glibc deste sistema e avisa.
#
# Prerequisitos:
#   uv                          (https://docs.astral.sh/uv/)
#   dpkg-deb                    (pacote dpkg, ja presente)
#   GitHub CLI (gh) autenticado — so necessario se for publicar
#
# Uso:
#   ./build_kiwiscribe_deb.sh                  # patch + publica + instala local
#   ./build_kiwiscribe_deb.sh minor            # minor + publica + instala local
#   ./build_kiwiscribe_deb.sh major            # major + publica + instala local
#   ./build_kiwiscribe_deb.sh --no-publish     # so gera o .deb (+ instala local)
#   ./build_kiwiscribe_deb.sh --no-bump        # empacota a versao atual
#   ./build_kiwiscribe_deb.sh --no-install     # nao instala o .deb nesta maquina
# ============================================================

set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$SCRIPT_DIR"

APP_NAME="Kiwiscribe"
PKG_NAME="kiwiscribe"
ICON_FILE="KiwiScribeSquared.ico"
LOGO_PNG="KiwiScribeSquared.png"
SPLASH_GIF="kiwi_scribe.gif"
TEMPLATE_DOCX="Degravacao_script.docx"
BUMP_SCRIPT="bump_version.py"
SOURCE_FILE="Kiwiscribe.py"
REQUIREMENTS="requirements_installer.txt"
PACKAGING_DIR="$SCRIPT_DIR/packaging/linux"
GITHUB_REPO="fgbkiwi/Kiwiscribe"
WORKDIR="$SCRIPT_DIR/build/linux"
PYTHON_VERSION_FILE="$SCRIPT_DIR/.python-version"

BUNDLE_FILES=(
    "Kiwiscribe.py"
    "KiwiscribeWord.py"
    "kiwiscribe_launcher.py"
    "kiwiscribe_splash.py"
    "kiwiscribe_updates.py"
    "credential_store.py"
    "browser_session.py"
    "zoom_downloader.py"
    "pje_downloader.py"
    "hearing_batch_runner.py"
    "credentials_dialog.py"
    "hearing_selection_dialog.py"
    "$TEMPLATE_DOCX"
    "$LOGO_PNG"
    "$SPLASH_GIF"
    "$ICON_FILE"
)

if [ -t 1 ]; then
    CYAN=$'\033[36m'
    GREEN=$'\033[32m'
    YELLOW=$'\033[33m'
    GRAY=$'\033[90m'
    RESET=$'\033[0m'
else
    CYAN=""
    GREEN=""
    YELLOW=""
    GRAY=""
    RESET=""
fi

die() {
    echo "${YELLOW}ERRO:${RESET} $*" >&2
    exit 1
}

usage() {
    cat <<EOF
Uso: $0 [patch|minor|major] [--no-publish] [--no-bump] [--no-install]

  patch|minor|major   componente do bump (padrao: patch)
  --no-publish        so gera o .deb, sem Release no GitHub
  --no-bump           usa APP_VERSION atual, sem alterar os fontes
  --no-install        nao instala o .deb nesta maquina apos o build
EOF
}

BUMP="patch"
PUBLISH=1
DO_BUMP=1
DO_INSTALL=1

for arg in "$@"; do
    case "$arg" in
        patch|minor|major) BUMP="$arg" ;;
        --no-publish|-NoPublish) PUBLISH=0 ;;
        --no-bump|-NoBump) DO_BUMP=0 ;;
        --no-install|-NoInstall) DO_INSTALL=0 ;;
        -h|--help) usage; exit 0 ;;
        *)
            echo "Argumento desconhecido: $arg" >&2
            usage
            exit 2
            ;;
    esac
done

echo "${CYAN}========================================${RESET}"
echo "${CYAN} Building Kiwiscribe Debian package${RESET}"
echo "${CYAN}========================================${RESET}"

command -v uv >/dev/null 2>&1 || die "uv nao encontrado. Instale em https://docs.astral.sh/uv/"
command -v dpkg-deb >/dev/null 2>&1 || die "dpkg-deb nao encontrado."
command -v dpkg >/dev/null 2>&1 || die "dpkg nao encontrado."

[ -f "$BUMP_SCRIPT" ] || die "Script de bump nao encontrado: '$BUMP_SCRIPT'."
[ -f "$REQUIREMENTS" ] || die "Arquivo de dependencias nao encontrado: '$REQUIREMENTS'."
[ -f "$ICON_FILE" ] || die "Icone do aplicativo nao encontrado: '$ICON_FILE'."
[ -f "$LOGO_PNG" ] || die "Logo PNG nao encontrado: '$LOGO_PNG'."
[ -f "$SPLASH_GIF" ] || die "Splash GIF nao encontrado: '$SPLASH_GIF'."
[ -f "$TEMPLATE_DOCX" ] || die "Template DOCX nao encontrado: '$TEMPLATE_DOCX'."
[ -f "$PACKAGING_DIR/kiwiscribe.sh" ] || die "Launcher nao encontrado em packaging/linux/."
[ -f "$PACKAGING_DIR/kiwiscribe.desktop" ] || die "Desktop entry nao encontrado em packaging/linux/."

for bundle_file in "${BUNDLE_FILES[@]}"; do
    [ -f "$bundle_file" ] || die "Arquivo obrigatorio ausente: '$bundle_file'."
done

if [ "$PUBLISH" -eq 1 ]; then
    command -v gh >/dev/null 2>&1 || die "GitHub CLI (gh) nao encontrado. Instale-o ou use --no-publish."
    gh auth status >/dev/null 2>&1 || die "GitHub CLI nao autenticado. Rode 'gh auth login' ou use --no-publish."
fi

if [ -f "$PYTHON_VERSION_FILE" ]; then
    PY_VER=$(tr -d '[:space:]' < "$PYTHON_VERSION_FILE")
else
    PY_VER="3.13"
fi
[ -n "$PY_VER" ] || die "Nao foi possivel determinar a versao do Python."

ARCH=$(dpkg --print-architecture)
case "$ARCH" in
    amd64) WHEEL_PLATFORM="x86_64-manylinux_2_35" ;;
    arm64) WHEEL_PLATFORM="aarch64-manylinux_2_35" ;;
    *) WHEEL_PLATFORM="" ;;
esac

echo "${GRAY}  Python alvo: $PY_VER${RESET}"
echo "${GRAY}  Arquitetura: $ARCH${RESET}"

# --- Interpretador empacotado (python-build-standalone via uv) -----------
echo ""
echo "${CYAN}[0/5] Preparando CPython $PY_VER...${RESET}"
if ! uv python find "$PY_VER" >/dev/null 2>&1; then
    uv python install "$PY_VER"
fi
PY_BIN=$(readlink -f "$(uv python find "$PY_VER")")
PY_PREFIX=$(dirname "$(dirname "$PY_BIN")")
[ -x "$PY_BIN" ] || die "Interpretador nao encontrado em '$PY_BIN'."
[ -d "$PY_PREFIX/lib" ] || die "Prefixo do CPython incompleto: '$PY_PREFIX'."

# --- Bump de versao (fonte unica: APP_VERSION em Kiwiscribe.py) --------
if [ "$DO_BUMP" -eq 1 ]; then
    echo ""
    echo "${CYAN}[1/5] Incrementando versao ($BUMP)...${RESET}"
    bump_output=$("$PY_BIN" "$BUMP_SCRIPT" "$BUMP")
    VERSION=$(printf '%s\n' "$bump_output" | tail -n 1 | tr -d '[:space:]')
else
    echo ""
    echo "${CYAN}[1/5] Lendo versao atual (--no-bump)...${RESET}"
    VERSION=$(sed -n 's/^APP_VERSION = ["'\'']\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)["'\''].*/\1/p' "$SOURCE_FILE" | head -n 1)
fi

if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    die "Versao invalida obtida do projeto: '${VERSION:-}'."
fi
echo "${GREEN}Versao: $VERSION${RESET}"

TAG="v$VERSION"
DEB_NAME="${APP_NAME}_${VERSION}_${ARCH}.deb"
DEB_OUT="$SCRIPT_DIR/build/deb/$DEB_NAME"

# --- Copiar o interpretador e instalar dependencias ----------------------
echo ""
echo "${CYAN}[2/5] Montando runtime em $WORKDIR...${RESET}"
rm -rf "$WORKDIR"
BUNDLE="$WORKDIR/bundle"
mkdir -p "$BUNDLE"
cp -a "$PY_PREFIX" "$BUNDLE/python"

install_deps() {
    local platform_args=()
    if [ -n "${1:-}" ]; then
        platform_args=(--python-platform "$1")
    fi
    uv pip install --quiet \
        --python "$BUNDLE/python/bin/python3" \
        --break-system-packages \
        --only-binary :all: \
        "${platform_args[@]}" \
        -r "$REQUIREMENTS"
}

if [ -n "$WHEEL_PLATFORM" ]; then
    echo "${GRAY}  Tentando wheels $WHEEL_PLATFORM (Ubuntu/Pop!_OS 22.04+)${RESET}"
    if ! install_deps "$WHEEL_PLATFORM"; then
        echo "${YELLOW}  Sem conjunto completo de wheels $WHEEL_PLATFORM. Usando a glibc deste sistema; o .deb pode nao abrir em Ubuntu/Pop mais antigos.${RESET}"
        install_deps ""
    fi
else
    install_deps ""
fi
echo "${GRAY}  Dependencias instaladas${RESET}"

for bundle_file in "${BUNDLE_FILES[@]}"; do
    install -m 0644 "$bundle_file" "$BUNDLE/$(basename "$bundle_file")"
done

# --- Arvore do pacote ----------------------------------------------------
echo ""
echo "${CYAN}[3/5] Montando arvore do pacote .deb...${RESET}"
ROOT="$WORKDIR/root"
mkdir -p \
    "$ROOT/DEBIAN" \
    "$ROOT/opt" \
    "$ROOT/usr/bin" \
    "$ROOT/usr/share/applications" \
    "$ROOT/usr/share/doc/$PKG_NAME"

mv "$BUNDLE" "$ROOT/opt/$PKG_NAME"

echo "${GRAY}  Conferindo import no prefixo final...${RESET}"
(
    cd /tmp
    QT_QPA_PLATFORM=offscreen "$ROOT/opt/$PKG_NAME/python/bin/python3" -c \
        "import sys; sys.path.insert(0, '$ROOT/opt/$PKG_NAME'); import Kiwiscribe; print(Kiwiscribe.APP_VERSION)"
) | grep -qx "$VERSION" || die "O runtime empacotado nao importou o Kiwiscribe $VERSION."
find "$ROOT/opt/$PKG_NAME" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true

install -m 0755 "$PACKAGING_DIR/kiwiscribe.sh" "$ROOT/usr/bin/$PKG_NAME"
install -m 0644 "$PACKAGING_DIR/kiwiscribe.desktop" "$ROOT/usr/share/applications/$PKG_NAME.desktop"
install -m 0755 "$PACKAGING_DIR/postinst" "$ROOT/DEBIAN/postinst"
install -m 0755 "$PACKAGING_DIR/postrm" "$ROOT/DEBIAN/postrm"

ICON_TMP="$WORKDIR/icons"
if QT_QPA_PLATFORM=offscreen "$ROOT/opt/$PKG_NAME/python/bin/python3" \
    "$PACKAGING_DIR/export_icons.py" "$ICON_FILE" "$ICON_TMP"
then
    for size in 16 24 32 48 64 128 256; do
        dest_dir="$ROOT/usr/share/icons/hicolor/${size}x${size}/apps"
        mkdir -p "$dest_dir"
        install -m 0644 "$ICON_TMP/${size}.png" "$dest_dir/$PKG_NAME.png"
    done
    echo "${GRAY}  Icones hicolor gerados a partir de $ICON_FILE${RESET}"
else
    dest_dir="$ROOT/usr/share/icons/hicolor/256x256/apps"
    mkdir -p "$dest_dir"
    install -m 0644 "$LOGO_PNG" "$dest_dir/$PKG_NAME.png"
    echo "${YELLOW}  Exportacao do .ico falhou; usando $LOGO_PNG como icone do menu.${RESET}"
fi

cat > "$ROOT/usr/share/doc/$PKG_NAME/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: $APP_NAME
Source: https://github.com/$GITHUB_REPO

Files: *
Copyright: fgbkiwi
License: LicenseRef-proprietary
 Distribuido pelo autor via GitHub Releases.
EOF

INSTALLED_KB=$(du -sk "$ROOT/opt" "$ROOT/usr" | awk '{s += $1} END {print s}')

cat > "$ROOT/DEBIAN/control" <<EOF
Package: $PKG_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Maintainer: fgbkiwi <fgbkiwi@users.noreply.github.com>
Installed-Size: $INSTALLED_KB
Depends: libc6, libstdc++6, libgcc-s1, zlib1g, ca-certificates, libglib2.0-0t64 | libglib2.0-0, libgl1, libegl1, libfontconfig1, libfreetype6, libxkbcommon0, libdbus-1-3, libxcb1, libxcb-cursor0, libxcb-xinerama0, libx11-6, libxext6, libxi6, libsm6, libice6, libwayland-client0, libwayland-cursor0, libwayland-egl1
Recommends: xdg-utils, policykit-1
Homepage: https://github.com/$GITHUB_REPO
Description: Transcricao e pos-processamento de audiencias trabalhistas
 Kiwiscribe transcreve gravacoes de audiencias, aplica pos-processamento
 com LLMs e gera documentos Word (.docx) a partir da transcricao.
EOF

chmod -R u+rwX,go+rX "$ROOT"
chmod 0755 "$ROOT/usr/bin/$PKG_NAME" "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/postrm"
chmod 0755 "$ROOT/opt/$PKG_NAME/python/bin/python3" "$ROOT/opt/$PKG_NAME/python/bin/python3."* 2>/dev/null || true

# --- Empacotar -----------------------------------------------------------
echo ""
echo "${CYAN}[4/5] Gerando $DEB_NAME...${RESET}"
mkdir -p "$(dirname "$DEB_OUT")"
rm -f "$DEB_OUT"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$DEB_OUT"

[ -f "$DEB_OUT" ] || die "Nenhum pacote .deb foi gerado em build/deb."
dpkg-deb --info "$DEB_OUT" >/dev/null || die "O pacote gerado nao passou na leitura do dpkg-deb."

echo ""
echo "${GREEN}========================================${RESET}"
echo "${GREEN} DEB BUILD SUCCESSFUL!${RESET}"
echo "${GREEN}========================================${RESET}"
echo "Versao:  $VERSION"
echo "Pacote:  $DEB_OUT"
echo "${GRAY}$(dpkg-deb --show "$DEB_OUT")${RESET}"

# --- Publicar Release no GitHub ------------------------------------------
if [ "$PUBLISH" -eq 0 ]; then
    echo ""
    echo "${YELLOW}Publicacao no GitHub omitida (--no-publish).${RESET}"
    echo "${GRAY}Para publicar depois:${RESET}"
    echo "${GRAY}  gh release create $TAG \"$DEB_OUT\" --repo $GITHUB_REPO --title \"$APP_NAME $VERSION\" --latest${RESET}"
    echo "${GRAY}  # ou, se a release ja existir:${RESET}"
    echo "${GRAY}  gh release upload $TAG \"$DEB_OUT\" --repo $GITHUB_REPO --clobber${RESET}"
else
    echo ""
    echo "${CYAN}[5/6] Publicando Release $TAG no GitHub...${RESET}"

    NOTES=$(cat <<EOF
Pacote Debian do $APP_NAME $VERSION para Pop!_OS e Ubuntu.

Baixe o arquivo .deb e abra-o (Eddy no Pop!_OS, ou o instalador de software no Ubuntu). No terminal:

    sudo apt install ./$DEB_NAME

O aplicativo verifica atualizacoes automaticamente (no maximo 1x por dia) nesta pagina de Releases.
EOF
)

    if gh release view "$TAG" --repo "$GITHUB_REPO" >/dev/null 2>&1; then
        echo "${GRAY}  A Release $TAG ja existe. Anexando o .deb como asset.${RESET}"
        gh release upload "$TAG" "$DEB_OUT" --repo "$GITHUB_REPO" --clobber
    else
        gh release create "$TAG" "$DEB_OUT" \
            --repo "$GITHUB_REPO" \
            --title "$APP_NAME $VERSION" \
            --notes "$NOTES" \
            --latest
    fi

    release_url="https://github.com/$GITHUB_REPO/releases/tag/$TAG"
    echo "${GREEN}Release publicada: $release_url${RESET}"
    if [ "$DO_BUMP" -eq 1 ]; then
        echo "${YELLOW}Lembre-se de fazer commit/push do bump de versao ($VERSION) se ainda nao estiver no remoto.${RESET}"
    fi
fi

# --- Instalar localmente (menu do Pop!_OS / Ubuntu) ----------------------
refresh_desktop_menu() {
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database -q /usr/share/applications 2>/dev/null || true
        if [ -d "${XDG_DATA_HOME:-$HOME/.local/share}/applications" ]; then
            update-desktop-database -q "${XDG_DATA_HOME:-$HOME/.local/share}/applications" 2>/dev/null || true
        fi
    fi
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
    fi
    # COSMIC (Pop!_OS) guarda cache do App Library; reiniciar faz o atalho aparecer.
    if command -v cosmic-app-library >/dev/null 2>&1; then
        pkill -x cosmic-app-library 2>/dev/null || true
    fi
    if command -v cosmic-launcher >/dev/null 2>&1; then
        pkill -x cosmic-launcher 2>/dev/null || true
    fi
}

install_local_deb() {
    local deb_path="$1"
    local apt_bin=""
    local elev=""

    if command -v apt-get >/dev/null 2>&1; then
        apt_bin=$(command -v apt-get)
    elif command -v apt >/dev/null 2>&1; then
        apt_bin=$(command -v apt)
    else
        die "Nem apt-get nem apt encontrados para instalar o pacote."
    fi

    if [ "$(id -u)" -eq 0 ]; then
        elev=""
    elif command -v pkexec >/dev/null 2>&1; then
        elev="pkexec"
    elif command -v sudo >/dev/null 2>&1; then
        elev="sudo"
    else
        die "Preciso de pkexec ou sudo para instalar o .deb no sistema."
    fi

    echo "${GRAY}  Comando: ${elev:+$elev }$apt_bin install -y $deb_path${RESET}"
    if [ -n "$elev" ]; then
        "$elev" "$apt_bin" install -y "$deb_path"
    else
        "$apt_bin" install -y "$deb_path"
    fi
}

if [ "$DO_INSTALL" -eq 0 ]; then
    echo ""
    echo "${YELLOW}Instalacao local omitida (--no-install).${RESET}"
    echo "${GRAY}Para instalar e aparecer no menu:${RESET}"
    echo "${GRAY}  sudo apt install ./build/deb/$DEB_NAME${RESET}"
else
    echo ""
    echo "${CYAN}[6/6] Instalando $DEB_NAME nesta maquina...${RESET}"
    install_local_deb "$DEB_OUT"

    if ! dpkg -s "$PKG_NAME" >/dev/null 2>&1; then
        die "O pacote $PKG_NAME nao ficou instalado apos apt install."
    fi
    if [ ! -f "/usr/share/applications/$PKG_NAME.desktop" ]; then
        die "Atalho /usr/share/applications/$PKG_NAME.desktop nao foi instalado."
    fi
    if [ ! -x "/usr/bin/$PKG_NAME" ]; then
        die "Launcher /usr/bin/$PKG_NAME nao foi instalado."
    fi

    refresh_desktop_menu
    echo "${GREEN}Pacote instalado. Atalho:${RESET} /usr/share/applications/$PKG_NAME.desktop"
    echo "${GRAY}No Pop!_OS (COSMIC), abra de novo o App Library / Super+A e procure por Kiwiscribe.${RESET}"
fi

echo ""
echo "${GREEN}Build concluido!${RESET}"
echo "${GRAY}Pacote: $DEB_OUT${RESET}"
if [ "$DO_INSTALL" -eq 1 ]; then
    echo "${GRAY}Launcher: /usr/bin/$PKG_NAME${RESET}"
fi
