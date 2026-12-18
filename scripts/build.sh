#!/usr/bin/env bash
# Build into a fresh private directory. Only switch the active link on success.
set -euo pipefail
cd "$(dirname "$0")/.."
dest=${1:?runtime directory required}
mode=${2:-tools}
cache=${XDG_CACHE_HOME:-$HOME/.cache}/xess-mtl/sources
mkdir -p "$dest" "$cache"
work=$(mktemp -d "$dest/build.XXXXXXXX")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

source_tree() {
    local name=$1 repo=$2 rev=$3 sha=$4
    shift 4
    local archive="$cache/$name.tar"
    if [[ ! -f $archive ]]; then
        git init -q "$tmp/$name"
        git -C "$tmp/$name" fetch -q --depth=1 "https://github.com/$repo.git" "$rev"
        git -C "$tmp/$name" archive "$rev" "$@" > "$tmp/$name.tar"
        echo "$sha  $tmp/$name.tar" | sha256sum -c -
        cp "$tmp/$name.tar" "$archive"
    fi
    echo "$sha  $archive" | sha256sum -c -
    tar xf "$archive" -C "$work"
}
source_tree upstream HHHHanasak1/xess-xmx-linux 8ef5dadf80f13290278ad57053abf075df75abcc \
  7212ead56b80523c5b03bb1bcd5c8a0f3e4db9eb4dfdd19cbc4c13db2cd85c7c shim common tools patches
source_tree headers KhronosGroup/Vulkan-Headers 69adb3b9f65bd88e3b1794dc04dd3a9de660f13b \
  680fe5bb91f4faab4c048b805eab85c37c72d3a64533d111259f972d296269ef include
for file in patches/{shim,compiler}/*.patch; do
    patch --batch --forward --fuzz=0 -p1 -d "$work" < "$file"
done
gcc -O2 -Wall -Wextra -fPIC -shared -I"$work/include" layer-fgcap/fgcap_layer.c \
  -o "$work/libVkLayer_xess_fgcap.so" -ldl -lpthread
gcc -Wall -Wextra layer-fgcap/test_fgcap_trigger.c -o "$tmp/trigger"
(cd "$tmp" && ./trigger)
bash scripts/test-options.sh "$work" "$tmp"
python3 src/diagnostics/check_hook.py "$work/shim/src/dll"
cmake -S "$work/shim" -B "$work/release" -G Ninja \
  -DCMAKE_TOOLCHAIN_FILE="$work/shim/toolchain-mingw64.cmake" \
  -DCMAKE_BUILD_TYPE=Release -DIGDEXT_DEBUG=OFF \
  -DCMAKE_SHARED_LINKER_FLAGS=-Wl,--no-insert-timestamp
cmake --build "$work/release" --parallel 3
cp "$work/release/igdext64.dll" "$work/"
files=(igdext64.dll libVkLayer_xess_fgcap.so tools/cm-compile.sh tools/cmk_pack.py)
if [[ $mode == full ]]; then
    bash scripts/runtime.sh "$work" "$cache"
    files+=(libvulkan_intel.so)
fi
(cd "$work" && sha256sum "${files[@]}" > checksums)
ln -s "$work" "$work/active"
mv -Tf "$work/active" "$dest/current"
echo "Activated $work ($mode)"
