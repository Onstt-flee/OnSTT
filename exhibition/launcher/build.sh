#!/usr/bin/env bash
set -euo pipefail
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
target=${1:?Usage: build.sh /mnt/c/path/ONSTT_Launcher.exe}
compiler=/mnt/c/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe
"$compiler" /nologo /target:winexe /platform:anycpu /optimize+ \
    "/out:$(wslpath -w "$(realpath -m "$target")")" \
    /reference:System.Windows.Forms.dll /reference:System.Drawing.dll /reference:System.Web.Extensions.dll \
    "$(wslpath -w "$source_dir/Launcher.cs")" "$(wslpath -w "$source_dir/Bridge.cs")"
