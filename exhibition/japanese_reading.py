"""Offline MeCab/IPADIC readings with a limited dictionary fallback."""
import logging
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path

from pronunciation import hangul_reading

KANJI = re.compile(r"[一-龯々]")
KANA_OR_MARKS = re.compile(r"[ぁ-ゖァ-ヶー 、。！？,.!?・]+")
REGIONS_KO = {
    "日本": "일본", "韓国": "한국", "東京": "도쿄", "大阪": "오사카",
    "京都": "교토", "神戸": "고베", "奈良": "나라", "北海道": "홋카이도",
    "広島": "히로시마", "福岡": "후쿠오카", "沖縄": "오키나와",
    "札幌": "삿포로", "横浜": "요코하마", "名古屋": "나고야",
}


class JapaneseReading:
    def __init__(self, root):
        bundle = Path(os.environ.get("ONSTT_MECAB_HOME", str(root / "mecab")))
        executable = bundle / "bin/mecab"
        self.env = None
        if executable.is_file():
            self.command = [str(executable), "-r", "/dev/null", "-d", str(bundle / "dic")]
            self.env = {**os.environ, "LD_LIBRARY_PATH": str(bundle / "lib")}
        else:
            system_mecab = shutil.which("mecab")
            self.command = [system_mecab] if system_mecab else None

    def lookup(self, sentence, words, *, timeout=2):
        if not self.command or timeout <= 0:
            return None, {}
        hints = {word["matched_form"]: word["reading"] for word in words if word["reading"]}
        japanese = unicodedata.normalize("NFKC", sentence)
        try:
            result = subprocess.run(self.command, input=japanese + "\n", check=True, capture_output=True,
                                    text=True, encoding="utf-8", env=self.env, timeout=timeout)
            out = self.groups(result.stdout, hints)
            locations = {}
            for line in result.stdout.splitlines():
                surface, _, raw = line.partition("\t")
                if raw.startswith("名詞,固有名詞,地域,") and surface in REGIONS_KO:
                    locations[surface] = REGIONS_KO[surface]
            return (hangul_reading(out) if out else None), locations
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logging.warning("Offline Japanese reading unavailable: %s", exc)
            return None, {}

    @staticmethod
    def groups(result, hints):
        groups = []
        prefix = False
        for line in result.splitlines():
            if line == "EOS":
                break
            surface, separator, raw = line.partition("\t")
            if not separator:
                continue
            features = raw.split(",")
            pos = features[0]
            value = features[7] if len(features) > 7 and features[7] != "*" else hints.get(surface, surface)
            if pos == "助詞":
                value = {"は": "わ", "へ": "え", "を": "お"}.get(surface, value)
            if KANJI.search(value):
                return None
            if not KANA_OR_MARKS.fullmatch(value):
                return None
            attaches = prefix or pos in {"助詞", "助動詞", "記号"} or features[1] in {"接尾", "非自立"}
            if groups and attaches:
                groups[-1] += value
            else:
                groups.append(value)
            prefix = pos == "接頭詞"
        return " ".join(groups)
