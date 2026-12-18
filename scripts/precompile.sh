#!/usr/bin/env bash
# Resume into a fresh private directory. Never run tools from the previous build.
set -euo pipefail
export LC_ALL=C
script=$(realpath -e "$0")
runtime=$(realpath -e "${1:?runtime required}")
inputs=$(realpath -e "${2:?kernel directory required}")
mkdir -p "${3:?output directory required}"
root=$(realpath -e "$3")
shift 3
previous=
if (( $# )); then
    if [[ $# != 2 || $1 != --resume ]]; then
        echo "Usage: bash scripts/precompile.sh RUNTIME INPUTS OUTPUT [--resume DIRECTORY]" >&2
        exit 2
    fi
    previous=$(realpath -e -- "$2")
    [[ ${previous%/*} == "$root" && ${previous##*/} == mtl-cmk.???????? ]]
    test -f "$previous/inputs.sha256"
fi
out=$(mktemp -d "$root/mtl-cmk.XXXXXXXX")
echo "$out"
cp "$runtime/tools/cm-compile.sh" "$runtime/tools/cmk_pack.py" "$out/"
export CM_LOG="$out/compile.log" XMX_IGC_DIR="$runtime/igc" CM_PCI_ID=0x7d55 CM_DEVICE=0x7d55
export CM_REVISION=8 CM_GRF_BYTES=32
unset CM_OUT_DIR CM_BINDLESS CM_MAX_GRF CM_NO_LOAD_PAYLOAD LD_LIBRARY_PATH
files=("$inputs"/*.spv)
[[ -f ${files[0]} ]]
# Fingerprint the actual tool copies, compiler libraries, flags and kernel inputs.
{
    sha256sum "$script" "$inputs"/*.spv "$inputs"/*.opt
    (cd "$out" && sha256sum cm-compile.sh cmk_pack.py)
    (cd "$XMX_IGC_DIR" && find -L . -type f -print0 | sort -z | xargs -0 -r sha256sum)
} > "$out/inputs.sha256"
if [[ -n $previous ]] && ! cmp -s "$previous/inputs.sha256" "$out/inputs.sha256"; then
    echo "Build inputs changed. Start a fresh build without --resume." >&2
    exit 1
fi
# Copy all validated hits before beginning any potentially slow compiler work.
for file in "${files[@]}"; do
    key=${file##*/}
    [[ $key =~ ^[a-zA-Z0-9_-]+\.spv$ ]] || exit 2
    name=${key%.spv}.cmk
    test -s "${file%.spv}.opt"
    if [[ -n $previous && -s $previous/$name && ! -L $previous/$name && -f $previous/$name.sha256 ]]; then
        cp -- "$previous/$name" "$out/$name"
        if (cd "$out" && sha256sum "$name") | cmp -s - "$previous/$name.sha256"; then
            cp -- "$previous/$name.sha256" "$out/$name.sha256"
            echo "cache verified: $name" >> "$CM_LOG"
        else
            rm -- "$out/$name"
            echo "cache rejected: $name" >> "$CM_LOG"
        fi
    fi
done
for file in "${files[@]}"; do
    key=${file##*/}
    [[ $key =~ ^[a-zA-Z0-9_-]+\.spv$ ]] || exit 2
    name=${key%.spv}.cmk
    [[ -f $out/$name.sha256 ]] && continue
    bash "$out/cm-compile.sh" "$file" "${file%.spv}.opt" "$out/$name"
    test -s "$out/$name"
    (cd "$out" && sha256sum "$name" > "$name.sha256")
done
(cd "$out" && cat ./*.cmk.sha256 > manifest.tmp &&
    sha256sum cm-compile.sh cmk_pack.py inputs.sha256 >> manifest.tmp &&
    sha256sum --quiet -c manifest.tmp && mv manifest.tmp manifest.sha256)
