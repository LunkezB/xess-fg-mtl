#!/usr/bin/env bash
# Build the private ANV driver and unpack verified compiler packages.
set -euo pipefail
work=$1
cache=$2
download() {
    local file=$1 url=$2 sha=$3
    if [[ ! -f $file ]]; then
        curl -fsSL "$url" -o "$work/download"
        echo "$sha  $work/download" | sha256sum -c -
        mv "$work/download" "$file"
    fi
    echo "$sha  $file" | sha256sum -c -
}
package() {
    local name=$1 repo=$2 tag=$3 prefix=$4 sha=$5
    local url="" deb="$cache/$name-$tag.deb"
    if [[ ! -f $deb ]]; then
        url=$(curl -fsSL "https://api.github.com/repos/intel/$repo/releases/tags/$tag" |
          python3 -c 'import json,sys
url, = (a["browser_download_url"] for a in json.load(sys.stdin)["assets"]
        if a["name"].startswith(sys.argv[1]) and a["name"].endswith("amd64.deb"))
print(url)' "$prefix")
    fi
    download "$deb" "$url" "$sha"
    mkdir "$work/$name-pkg"
    (cd "$work/$name-pkg" && ar x "$deb" && tar xf data.tar.*)
    mv "$work/$name-pkg/usr" "$work/igc/$name"
}
mkdir "$work/igc"
package igc intel-graphics-compiler v2.10.10 intel-igc-core-2_2.10.10 \
    ec3b8e6bb3d6371d3b9963c32ddb1d5315e6b0c3f4ae1d91a7515b5a8907ffe6
package neo compute-runtime 25.18.33578.6 intel-ocloc_25.18.33578.6 \
    c772db8891539890237d50c357af1480b22cbd859c0b8afb5355f605a818d758
download "$cache/mesa-26.3.1.tar.xz" https://archive.mesa3d.org/mesa-26.3.1.tar.xz \
    4e4e438eac7b840a9383988cbb7c08dad8041da544b9319fc26d319fa7348961
cd "$work"
tar xf "$cache/mesa-26.3.1.tar.xz"
cd mesa-26.3.1
for file in ../patches/mesa-26.3/0*.patch; do
    patch --batch --forward --fuzz=0 -p1 < "$file"
done
meson setup build --wrap-mode=nodownload -Dprefix=/usr -Dsysconfdir=/etc -Dbuildtype=release \
    -Dvulkan-drivers=intel -Dgallium-drivers= -Dglx=disabled -Dgbm=disabled -Degl=disabled \
    -Dgles1=disabled -Dgles2=disabled -Dopengl=false -Dllvm=enabled -Dintel-rt=enabled \
    -Dvideo-codecs= -Dvulkan-layers= -Dtools=
ninja -C build src/intel/vulkan/libvulkan_intel.so
cp build/src/intel/vulkan/libvulkan_intel.so "$work/"
