#!/usr/bin/env bash
set -euo pipefail

packages=$(realpath "${1:?Ubuntu packages directory required}")
bundle=$(realpath -m "${2:?Output directory required}")
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT

for name in mecab libmecab2 mecab-utils mecab-ipadic; do
    files=("$packages"/"${name}"_*.deb)
    [[ "${#files[@]}" -eq 1 && -f "${files[0]}" ]]
    dpkg-deb -x "${files[0]}" "$stage"
done

usr="$stage/usr"
mkdir -p "$bundle"/{bin,lib,dic,licenses}
install -m755 "$usr/bin/mecab" "$bundle/bin/mecab"
install -m755 "$usr/lib/x86_64-linux-gnu/libmecab.so.2.0.0" "$bundle/lib/libmecab.so.2"
for name in mecab libmecab2 mecab-ipadic; do
    install -m644 "$usr/share/doc/$name/copyright" "$bundle/licenses/$name.txt"
done
ipadic="$usr/share/mecab/dic/ipadic"
install -m644 "$ipadic/dicrc" "$bundle/dic/dicrc"
LD_LIBRARY_PATH="$bundle/lib" "$usr/lib/mecab/mecab-dict-index" \
    -d "$ipadic" -o "$bundle/dic" -f EUC-JP -t UTF-8
