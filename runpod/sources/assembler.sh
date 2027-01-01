#!/bin/bash
# Fabrique install-runpod.sh (a la racine) : install.head + workflows + server.py + install.tail.
# Usage : bash runpod/sources/assembler.sh [server.py]   (par defaut mcp/server.py du depot)
set -e
D=$(dirname "$(readlink -f "$0")"); RACINE=$(readlink -f "$D/../.."); SRV=${1:-$RACINE/mcp/server.py}; WF=$RACINE/workflows/
tmp=$(mktemp)
for f in "$WF"*.json; do
  [ -f "$f" ] || continue
  n=$(basename "$f")
  { echo "  cat > \"\$MCP_DIR/workflows/$n\" <<'WFJSON'"; cat "$f"; [ -n "$(tail -c1 "$f")" ] && echo; echo "WFJSON"; } >> "$tmp"
done
K=$RACINE/images-realistes/
if [ -f "${K}krea2_turbo_realiste_api.json" ]; then
  echo '  if [ "$LTX_KREA" = 1 ]; then' >> "$tmp"
  for f in "${K}krea2_turbo_realiste_api.json" "${K}styles.json"; do
    [ -f "$f" ] || continue
    n=$(basename "$f")
    { echo "  cat > \"\$MCP_DIR/workflows/$n\" <<'WFJSON'"; cat "$f"; [ -n "$(tail -c1 "$f")" ] && echo; echo "WFJSON"; } >> "$tmp"
  done
  echo '  else' >> "$tmp"
  echo '    mv -f "$MCP_DIR/workflows/krea2_turbo_realiste_api.json" "$MCP_DIR/krea2-desactive.json" 2>/dev/null' >> "$tmp"
  echo '  fi' >> "$tmp"
fi
for m in MCPPY WFJSON FIN_DU_SCRIPT; do ! grep -qx "$m" "$SRV" "$WF"*.json "$K"*.json 2>/dev/null || { echo "marqueur $m present dans un fichier embarque"; exit 1; }; done
{ sed -e "/^@@WORKFLOWS@@\$/{r $tmp" -e 'd}' "$D/install.head"; cat "$SRV"; [ -n "$(tail -c1 "$SRV")" ] && echo; cat "$D/install.tail"; } > "$RACINE/install-runpod.sh"
bash -n "$RACINE/install-runpod.sh"
{ echo "set +H"; echo "cat > /root/install-runpod.sh <<'FIN_DU_SCRIPT'"; cat "$RACINE/install-runpod.sh"; echo "FIN_DU_SCRIPT"; echo 'chmod +x /root/install-runpod.sh && bash /root/install-runpod.sh install'; } > "$D/../install-runpod-a-coller.txt"
rm -f "$tmp"; wc -c "$RACINE/install-runpod.sh" "$D/../install-runpod-a-coller.txt"
