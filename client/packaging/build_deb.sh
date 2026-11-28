#!/usr/bin/env bash
# Build the spacedesk-client .deb -- RUN ON LINUX MINT (needs dpkg-deb).
# Usage: bash client/packaging/build_deb.sh
# Output: client/spacedesk-client_<version>_all.deb
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLIENT_FILE="$SCRIPT_DIR/../spacedesk_client.py"
TREE="$SCRIPT_DIR/debian-tree"

[ -f "$CLIENT_FILE" ] || { echo "client file missing: $CLIENT_FILE" >&2; exit 1; }
[ -d "$TREE" ] || { echo "debian tree missing: $TREE" >&2; exit 1; }

VERSION="$(awk '/^Version:/ {print $2; exit}' "$TREE/DEBIAN/control")"
STAGE="$(mktemp -d)"
OUT_DEB="$SCRIPT_DIR/../spacedesk-client_${VERSION}_all.deb"
trap 'rm -rf "$STAGE"' EXIT

# 1) assemble the package root: static tree + the current client file
cp -a "$TREE/." "$STAGE/"
install -D -m 644 "$CLIENT_FILE" "$STAGE/usr/share/spacedesk-client/spacedesk_client.py"
chmod 755 "$STAGE/DEBIAN/postinst" "$STAGE/usr/bin/spacedesk-client"

# 2) md5sums of everything outside DEBIAN/ (paths relative to the package root)
(
    cd "$STAGE"
    find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums
)

# 3) build the .deb
dpkg-deb --build "$STAGE" "$OUT_DEB" >/dev/null
echo "Built: $OUT_DEB"
dpkg-deb --info "$OUT_DEB" | head -20
