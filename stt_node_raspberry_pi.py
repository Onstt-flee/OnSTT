import json
import os
import tempfile
import time
import threading
import sys
import select
import termios
import tty
from pathlib import Path

import requests
import speech_recognition as sr
from faster_whisper import WhisperModel


# ============================================================
# 기본 설정
# ============================================================

# Raspberry Pi에서는 FastAPI 서버가 실행 중인 PC의 LAN IP를 지정하세요.
# 예: export STT_API_URL=http://192.168.0.10:8000
API_URL = os.getenv("STT_API_URL", "http://192.168.0.10:8000").rstrip("/")

HEALTH_CHECK_URL = f"{API_URL}/health"
SESSION_API_URL = f"{API_URL}/sessions"
UTTERANCE_API_URL = f"{API_URL}/utterances"

TARGET_USER_ID = int(os.getenv("STT_USER_ID", "1"))

# Raspberry Pi에서는 속도를 위해 tiny를 기본값으로 사용.
# 성능 여유가 있으면 base로 변경 가능:
#   export WHISPER_MODEL=base
MODEL_SIZE = os.getenv("WHISPER_MODEL", "tiny")
LANGUAGE = "ja"

CONNECT_TIMEOUT = 5
ANALYZE_TIMEOUT = 130

RESULT_JSON_PATH = Path(__file__).resolve().parent / "result.json"


# ============================================================
# 서버 통신
# ============================================================

def check_server_health():
    print("📡 서버 연결 상태 확인 중... ({})".format(HEALTH_CHECK_URL))

    try:
        response = requests.get(HEALTH_CHECK_URL, timeout=CONNECT_TIMEOUT)

        if response.status_code == 200:
            print("✅ FastAPI 서버 연결 성공!")
            return True

        print(
            "❌ 서버 상태 확인 실패 (HTTP {}): {}".format(
                response.status_code,
                response.text
            )
        )
        return False

    except requests.RequestException as exc:
        print("❌ 서버 연결 실패: {}".format(exc))
        return False


def create_session():
    payload = {
        "user_id": TARGET_USER_ID,
        "topic": "일본어 STT 실시간 세션",
        "description": "faster-whisper STT 및 서버 분석 테스트",
    }

    print("⏳ 회화 세션 생성 요청 중... ({})".format(SESSION_API_URL))

    try:
        response = requests.post(
            SESSION_API_URL,
            json=payload,
            timeout=CONNECT_TIMEOUT,
        )

        if response.status_code not in (200, 201):
            print(
                "❌ 세션 생성 실패 (HTTP {}): {}".format(
                    response.status_code,
                    response.text
                )
            )
            return None

        data = response.json()

        session_id = data.get("id", data.get("session_id"))

        if session_id is None:
            print("❌ 서버 응답에서 세션 ID를 찾지 못했습니다: {}".format(data))
            return None

        session_id = int(session_id)

        print("✅ DB 세션 생성 성공!")
        print("🔗 연동된 세션 ID: {}".format(session_id))

        return session_id

    except requests.RequestException as exc:
        print("❌ 세션 생성 통신 오류: {}".format(exc))
        return None
    except (ValueError, TypeError) as exc:
        print("❌ 세션 응답 처리 오류: {}".format(exc))
        return None


def save_utterance(session_id, stt_text):
    payload = {
        "session_id": session_id,
        "stt_text": stt_text,
        "language": LANGUAGE,
        "stt_model": "faster-whisper-{}".format(MODEL_SIZE),
    }

    try:
        response = requests.post(
            UTTERANCE_API_URL,
            json=payload,
            timeout=CONNECT_TIMEOUT,
        )

        if response.status_code not in (200, 201):
            print(
                "❌ 발화 저장 실패 (HTTP {}): {}".format(
                    response.status_code,
                    response.text
                )
            )
            return None

        data = response.json()

        # DB가 실제 생성한 발화 ID를 그대로 사용
        utterance_id = data.get("id", data.get("utterance_id"))

        if utterance_id is None:
            print("❌ 서버 응답에서 발화 ID를 찾지 못했습니다: {}".format(data))
            return None

        utterance_id = int(utterance_id)

        print("📡 [성공] STT 결과가 DB에 저장되었습니다!")
        print("🔗 실제 저장된 Utterance ID: {}".format(utterance_id))

        return utterance_id

    except requests.RequestException as exc:
        print("❌ 발화 저장 통신 오류: {}".format(exc))
        return None
    except (ValueError, TypeError) as exc:
        print("❌ 발화 저장 응답 처리 오류: {}".format(exc))
        return None


def analyze_utterance(utterance_id):
    analyze_url = "{}/utterances/{}/analyze".format(API_URL, utterance_id)

    print("⏳ AI 분석 요청 중... (Utterance ID: {})".format(utterance_id))

    try:
        response = requests.post(
            analyze_url,
            timeout=ANALYZE_TIMEOUT,
        )

        if response.status_code != 200:
            print(
                "❌ 분석 실패 (HTTP {}): {}".format(
                    response.status_code,
                    response.text
                )
            )
            return None

        result = response.json()

        print("🤖 [분석 완료] 서버 분석 결과 수신 완료!")
        return result

    except requests.Timeout:
        print("❌ 분석 요청 시간 초과 ({}초)".format(ANALYZE_TIMEOUT))
        return None
    except requests.RequestException as exc:
        print("❌ 분석 통신 오류: {}".format(exc))
        return None


# ============================================================
# 결과 출력 / 프론트엔드 전달
# ============================================================

def print_analysis(raw_text, analysis_result):
    corrected_text = analysis_result.get("corrected_text") or raw_text
    feedback_ko = analysis_result.get("feedback_ko") or "분석 결과 없음"
    feedback_ja = analysis_result.get("feedback_ja") or "分析結果なし"

    print("\n" + "=" * 60)
    print("✨ [AI 학습 분석 결과]")
    print("  - 원본 텍스트 : {}".format(raw_text))
    print("  - 교정 텍스트 : {}".format(corrected_text))
    print("  - 🇰🇷 한글 해설 : {}".format(feedback_ko))
    print("  - 🇯🇵 일본어 해설 : {}".format(feedback_ja))
    print("=" * 60 + "\n")


def save_result_json(raw_text, analysis_result):
    result_data = {
        "raw_text": raw_text,
        "corrected_text": analysis_result.get("corrected_text") or raw_text,
        "feedback_ko": analysis_result.get("feedback_ko") or "분석 결과 없음",
        "feedback_ja": analysis_result.get("feedback_ja") or "分析結果なし",
    }

    temp_path = RESULT_JSON_PATH.with_suffix(".json.tmp")

    with temp_path.open("w", encoding="utf-8") as file:
        json.dump(
            result_data,
            file,
            ensure_ascii=False,
            indent=4,
        )

    temp_path.replace(RESULT_JSON_PATH)
    print("💾 프론트엔드 결과 갱신: {}".format(RESULT_JSON_PATH))


# ============================================================
# Whisper / 마이크 설정
# ============================================================

def get_model_settings():
    try:
        import torch

        if torch.cuda.is_available():
            print("🚀 CUDA 사용 가능: GPU STT 모드")
            return "cuda", "float16"

    except ImportError:
        pass

    print("💻 CUDA 미사용: CPU INT8 STT 모드")
    return "cpu", "int8"


def configure_microphone():
    recognizer = sr.Recognizer()

    # 말이 끝났다고 판단하는 대기 시간
    recognizer.pause_threshold = 0.8

    # 실제 발화로 인정할 최소 길이
    recognizer.phrase_threshold = 0.3

    # 앞뒤 무음 보존 길이
    recognizer.non_speaking_duration = 0.5

    try:
        microphone = sr.Microphone()
    except Exception as exc:
        print("❌ 마이크 초기화 실패: {}".format(exc))
        return None, None

    print("🎚️ 주변 소음 측정 중... 2초 동안 말하지 마세요.")

    with microphone as source:
        recognizer.adjust_for_ambient_noise(
            source,
            duration=2,
        )

    # 측정된 임계값이 실행 중 계속 흔들리지 않도록 고정
    recognizer.dynamic_energy_threshold = False

    print(
        "✅ 마이크 준비 완료! (고정 Energy Threshold: {:.2f})".format(
            recognizer.energy_threshold
        )
    )

    return recognizer, microphone


def transcribe_audio(stt_model, audio):
    temp_file_path = None

    try:
        with tempfile.NamedTemporaryFile(
            suffix=".wav",
            delete=False,
        ) as temp_file:
            temp_file.write(audio.get_wav_data())
            temp_file_path = temp_file.name

        segments, info = stt_model.transcribe(
            temp_file_path,

            # 일본어 고정
            language=LANGUAGE,

            # 정확도 우선
            beam_size=5,
            temperature=0.0,

            # 음성 구간 필터링
            vad_filter=True,
            vad_parameters={
                "min_silence_duration_ms": 500,
            },

            # 이전 발화를 다음 문장에 끌고 가지 않도록 해서
            # "コンチワ コンチワ" 같은 반복 환각 완화
            condition_on_previous_text=False,

            # 음성이 너무 애매한 구간의 환각 억제
            no_speech_threshold=0.6,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
        )

        text_parts = []

        for segment in segments:
            text = segment.text.strip()

            if text:
                text_parts.append(text)

        raw_text = " ".join(text_parts).strip()

        return raw_text

    finally:
        if temp_file_path:
            try:
                os.remove(temp_file_path)
            except OSError:
                pass


def is_suspicious_repetition(text):
    """
    완전히 같은 짧은 문자열이 두 번 이상 반복되는 경우를 감지.
    예:
        コンチワ コンチワ
        こんにちは こんにちは
    STT 결과를 임의 수정하지 않고 경고만 출력한다.
    """
    parts = text.split()

    if len(parts) < 2:
        return False

    if len(set(parts)) == 1:
        return True

    return False


# ============================================================
# 마이크 ON / OFF 키 제어 (Raspberry Pi / Linux)
# ============================================================

MIC_ON = threading.Event()
QUIT_REQUESTED = threading.Event()


def keyboard_control_loop():
    """
    Raspberry Pi / Linux 터미널 키 제어:
      SPACE : 마이크 ON/OFF
      Q     : 프로그램 종료

    Enter 없이 단일 키 입력을 읽기 위해 termios/tty 사용.
    시작 상태는 OFF.
    """
    if not sys.stdin.isatty():
        print("⚠️ 터미널 입력을 사용할 수 없습니다. Ctrl+C로 종료하세요.")
        return

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)

    try:
        tty.setcbreak(fd)

        while not QUIT_REQUESTED.is_set():
            readable, _, _ = select.select([sys.stdin], [], [], 0.1)

            if not readable:
                continue

            key = sys.stdin.read(1)

            if key == " ":
                if MIC_ON.is_set():
                    MIC_ON.clear()
                    print("\n🔴 마이크 OFF  |  [SPACE] 다시 켜기 / [Q] 종료")
                else:
                    MIC_ON.set()
                    print("\n🟢 마이크 ON   |  일본어로 말해주세요. [SPACE] 끄기 / [Q] 종료")

            elif key.lower() == "q":
                QUIT_REQUESTED.set()
                MIC_ON.clear()
                print("\n👋 종료 요청을 받았습니다.")

    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def start_keyboard_control():
    thread = threading.Thread(
        target=keyboard_control_loop,
        daemon=True,
    )
    thread.start()
    return thread


# ============================================================
# 메인 루프
# ============================================================

def run_stt_node():
    print("=" * 60)
    print("🎙️ Japanese STT Node - Raspberry Pi Version")
    print("🌐 API 서버: {}".format(API_URL))
    print("🧠 Whisper 모델: {}".format(MODEL_SIZE))
    print("=" * 60)

    if not check_server_health():
        print("🚨 FastAPI 서버에 연결할 수 없어 종료합니다.")
        return

    session_id = create_session()

    if session_id is None:
        print(
            "🚨 세션을 만들 수 없습니다. "
            "TARGET_USER_ID가 DB에 존재하는지도 확인하세요."
        )
        return

    device, compute_type = get_model_settings()

    print(
        "⏳ Whisper 모델 로딩 중... ({}, {}, {})".format(
            MODEL_SIZE,
            device,
            compute_type
        )
    )

    stt_model = WhisperModel(
        MODEL_SIZE,
        device=device,
        compute_type=compute_type,
    )

    print("✅ STT 엔진 준비 완료!")

    recognizer, microphone = configure_microphone()

    if recognizer is None or microphone is None:
        return

    # 시작 시 마이크는 OFF
    MIC_ON.clear()
    QUIT_REQUESTED.clear()
    start_keyboard_control()

    print("\n" + "=" * 60)
    print("🎛️ 마이크 키 제어")
    print("   [SPACE] : 마이크 ON / OFF")
    print("   [Q]     : 프로그램 종료")
    print("   시작 상태: 🔴 OFF")
    print("=" * 60)
    print("💡 말하고 싶을 때 SPACE를 눌러 마이크를 켜세요. Raspberry Pi 터미널에서 동작합니다.\n")

    try:
        while not QUIT_REQUESTED.is_set():

            # OFF 상태에서는 CPU를 거의 쓰지 않고 대기
            if not MIC_ON.is_set():
                time.sleep(0.1)
                continue

            try:
                with microphone as source:
                    # timeout을 짧게 잡아 OFF/종료 입력에 빨리 반응
                    audio = recognizer.listen(
                        source,
                        timeout=1,
                        phrase_time_limit=10,
                    )

            except sr.WaitTimeoutError:
                continue

            # 녹음 직후 OFF 또는 종료가 눌렸다면 새 분석을 시작하지 않음
            if QUIT_REQUESTED.is_set():
                break

            if not MIC_ON.is_set():
                print("⚠️ 마이크가 OFF되어 방금 입력은 처리하지 않습니다.")
                continue

            print("⏳ 음성 감지됨! STT 변환 중...")

            raw_text = transcribe_audio(
                stt_model,
                audio,
            )

            if not raw_text:
                print("⚠️ 인식된 텍스트가 없습니다.")
                continue

            print("-" * 60)
            print("🗣️ [STT 결과]")
            print("   {}".format(raw_text))

            if is_suspicious_repetition(raw_text):
                print(
                    "⚠️ 동일 표현 반복이 감지되었습니다. "
                    "STT 환각 또는 중복 인식 가능성이 있습니다."
                )

            print("-" * 60)

            utterance_id = save_utterance(
                session_id,
                raw_text,
            )

            if utterance_id is None:
                continue

            analysis_result = analyze_utterance(
                utterance_id
            )

            if analysis_result is None:
                continue

            print_analysis(
                raw_text,
                analysis_result,
            )

            save_result_json(
                raw_text,
                analysis_result,
            )

    except KeyboardInterrupt:
        print("\n👋 Ctrl+C로 종료합니다.")

    finally:
        QUIT_REQUESTED.set()
        MIC_ON.clear()
        print("🔴 마이크 OFF")


if __name__ == "__main__":
    run_stt_node()
