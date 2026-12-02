"""Approximate Japanese pronunciation in Hangul from a phonetic kana reading."""
import re

_ROWS = (
    ("あいうえお", "아 이 우 에 오"),
    ("かきくけこ", "카 키 쿠 케 코"),
    ("がぎぐげご", "가 기 구 게 고"),
    ("さしすせそ", "사 시 스 세 소"),
    ("ざじずぜぞ", "자 지 즈 제 조"),
    ("たちつてと", "타 치 츠 테 토"),
    ("だぢづでど", "다 지 즈 데 도"),
    ("なにぬねの", "나 니 누 네 노"),
    ("はひふへほ", "하 히 후 헤 호"),
    ("ばびぶべぼ", "바 비 부 베 보"),
    ("ぱぴぷぺぽ", "파 피 푸 페 포"),
    ("まみむめも", "마 미 무 메 모"),
    ("やゆよ", "야 유 요"),
    ("らりるれろ", "라 리 루 레 로"),
    ("わを", "와 오"),
    ("ぁぃぅぇぉ", "아 이 우 에 오"),
)
KANA = {kana: hangul for row, readings in _ROWS for kana, hangul in zip(row, readings.split())}
_COMBINATIONS = {
    "き": "캬 큐 쿄", "ぎ": "갸 규 교", "し": "샤 슈 쇼", "じ": "쟈 쥬 죠",
    "ち": "챠 츄 쵸", "に": "냐 뉴 뇨", "ひ": "햐 휴 효", "び": "뱌 뷰 뵤",
    "ぴ": "퍄 퓨 표", "み": "먀 뮤 묘", "り": "랴 류 료",
}
KANA.update({first + second: hangul for first, readings in _COMBINATIONS.items()
             for second, hangul in zip("ゃゅょ", readings.split())})
KANA.update({"ふぁ": "파", "ふぃ": "피", "ふぇ": "페", "ふぉ": "포",
             "てぃ": "티", "でぃ": "디", "うぃ": "위", "うぇ": "웨",
             "しぇ": "셰", "ちぇ": "체", "じぇ": "제", "ゔ": "부",
             "ゔぁ": "바", "ゔぃ": "비", "ゔぇ": "베", "ゔぉ": "보"})
VOWELS = "아이우에오야이유에요아에외요우워웨위유으의이"


def to_hiragana(text):
    return "".join(chr(ord(ch) - 96) if "ァ" <= ch <= "ヶ" else ch for ch in text)


def validate_kana_runs(sentence, kana):
    """Require the model to preserve the parts already written phonetically."""
    if not isinstance(kana, str):
        raise ValueError("모델이 일본어 발음 읽기를 반환하지 않았습니다.")
    runs = re.findall(r"[ぁ-ゖー]+", to_hiragana(sentence))
    reading = "".join(re.findall(r"[ぁ-ゖー]+", to_hiragana(kana)))
    particles = {"は": "[はわ]", "へ": "[へえ]", "を": "[をお]"}
    offset = 0
    for run in runs:
        pattern = "".join(particles.get(ch, ch) for ch in run)
        match = re.search(pattern, reading[offset:])
        if not match:
            raise ValueError("모델 발음에서 원문의 가나가 누락되었습니다.")
        offset += match.end()


def hangul_reading(text):
    if not isinstance(text, str) or not re.search("[ぁ-ゖァ-ヶ]", text):
        raise ValueError("모델이 일본어 발음 읽기를 반환하지 않았습니다.")
    text = to_hiragana(text.strip())
    out = []
    index = 0
    while index < len(text):
        ch = text[index]
        pair = text[index:index + 2]
        if len(pair) == 2 and pair in KANA:
            out.append(KANA[pair])
            index += 2
            continue
        if ch in KANA:
            out.append(KANA[ch])
        elif ch in "っんー" and out and "가" <= out[-1] <= "힣":
            syllable = ord(out[-1]) - 0xAC00
            next_kana = text[index + 1:index + 2]
            if ch == "ー":
                out.append(VOWELS[syllable // 28 % 21])
            elif syllable % 28 == 0:
                if ch == "っ":
                    final = 19
                elif next_kana and next_kana in "ばびぶべぼぱぴぷぺぽまみむめも":
                    final = 16
                elif next_kana and next_kana in "かきくけこがぎぐげご":
                    final = 21
                else:
                    final = 4
                out[-1] = chr(ord(out[-1]) + final)
        elif ch in " 、。！？,.!?・":
            out.append({"、": ",", "。": ".", "！": "!", "？": "?"}.get(ch, ch))
        else:
            raise ValueError(f"지원하지 않는 일본어 발음 문자: {ch}")
        index += 1
    return "".join(out)
