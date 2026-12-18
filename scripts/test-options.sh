#!/usr/bin/env bash
# Verify the actual argv received by ocloc in the patched driver helper.
set -euo pipefail
runtime=$1
tmp=$2
export XMX_IGC_DIR="$tmp" CM_OUT_DIR="$tmp" CM_LOG="$tmp/log"
export CM_DEVICE=0x7d55 CM_PCI_ID=0x7d55 CM_REVISION=8
mkdir -p "$tmp/neo/bin"
cat > "$tmp/neo/bin/ocloc" <<'STUB'
#!/bin/sh
printf '%s\n' "$@" > "$CM_OUT_DIR/args"
echo stub > "$CM_OUT_DIR/k_test.bin"
STUB
chmod +x "$tmp/neo/bin/ocloc"
echo "-doubleGRF -Xfinalizer '-presched' -ze-other" > "$tmp/test.opt"
for grf in 128 256; do
    CM_MAX_GRF=$grf sh "$runtime/tools/cm-compile.sh" "$tmp/test.spv" "$tmp/test.opt" "$tmp/test.cmk"
    grep -Fq -- "-Xfinalizer '-presched' -ze-other" "$tmp/args"
    if [[ $grf == 128 ]]; then
        if grep -Fq -- "-doubleGRF" "$tmp/args"; then exit 1; fi
    else
        grep -Fq -- "-doubleGRF" "$tmp/args"
    fi
done
