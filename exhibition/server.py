"""Local exhibition UI and MK3-to-FastAPI integration."""
import argparse
import hmac
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from deadline_http import (DEADLINE_HEADER, FALLBACK_BUDGET, PROCESSING_BUDGET,
                           open_until, remaining)
from japanese_reading import REGIONS_KO, JapaneseReading
from model_tasks import (
    BASE_ALIAS, JUDGMENT_ALIAS, KOREAN_NEGATION, NEGATION, TIME_TERMS,
    changes_tense, japanese_feedback, learning_payload,
)
from pronunciation import hangul_reading, validate_kana_runs

ROOT = Path(__file__).resolve().parent
LLM = "http://127.0.0.1:1234"
API = "http://127.0.0.1:8001"
CORRECTION_LLM = LLM
CORRECTION_API = "http://127.0.0.1:8002"
MODEL_ALIAS = BASE_ALIAS
# The dashboard polls every 450 ms. Leave time for polling and result publication.
DISPLAY_RESERVE = 0.6
LOCAL_READING_RESERVE = 0.35
RECORD_AGAIN = "문장의 의미를 정확하게 파악하기 어렵습니다. 다시 한번 발화해 주세요."
JAPANESE_TEXT = re.compile(r"[ぁ-ゖァ-ヶ一-龯]")
OPENER = build_opener(ProxyHandler({}))


def request(base, route, data=None, timeout=120, *, deadline=None):
    payload = None if data is None else json.dumps(data, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json"}
    if deadline is not None:
        headers[DEADLINE_HEADER] = str(deadline)
    req = Request(base + route, data=payload, headers=headers)
    try:
        opener = OPENER.open(req, timeout=timeout) if deadline is None else open_until(req, deadline)
        with opener as response:
            try:
                return json.load(response)
            except ValueError:
                if deadline is not None:
                    remaining(deadline)
                raise
    except HTTPError as exc:
        detail = exc.read(600).decode(errors="replace")
        raise RuntimeError(f"{route}: HTTP {exc.code} {detail}") from exc


def uncertain_correction(analysis=None):
    return {
        "corrected_text": None, "is_correct": None, "error_types": [],
        "model_name": (analysis or {}).get("model_name") or "unavailable",
        "adapter_name": (analysis or {}).get("adapter_name"),
        "correction_uncertain": True,
        "feedback_ko": RECORD_AGAIN,
        "feedback_ja": "文の意味を正確に把握できません。もう一度話してください。",
    }


def meaning_violations(original, corrected):
    violations = []
    if bool(NEGATION.search(original)) != bool(NEGATION.search(corrected)):
        violations.append("negation")
    if changes_tense(original, corrected):
        violations.append("tense")
    if any(original.count(term) != corrected.count(term) for term in (*TIME_TERMS, *REGIONS_KO)):
        violations.append("time or place")
    if re.findall(r"\d+", original) != re.findall(r"\d+", corrected):
        violations.append("quantity")
    return violations


def healthy(base):
    try:
        return request(base, "/health", timeout=1).get("status") == "ok"
    except (ValueError, OSError, RuntimeError):
        return False


class Exhibition:
    def __init__(self, config):
        self.config = config
        self.api = API
        self.llm = CORRECTION_LLM
        self.lock = threading.RLock()
        self.state = {"uart": None, "mk3": "WAIT", "mic": False, "phase": "idle",
                      "llm": "확인 중", "api": "확인 중",
                      "correction_llm": "확인 중", "correction_api": "확인 중"}
        self.logs = deque(maxlen=80)
        self.segments = []
        self.capture_started = None
        self.capture_ended = None
        self.model_load_us = None
        self.result_number = 0
        self.result_published = None
        self.pending_at = 0
        self.last_bridge = 0
        self.command = None
        self.session = None
        self.reading = JapaneseReading(ROOT)
        backend = Path(config["wsl_backend"])
        sys.path.insert(0, str(backend))
        from analyzer.vocab_retriever import retrieve_vocab
        self.retrieve_vocab = retrieve_vocab

    def snapshot(self):
        with self.lock:
            if time.monotonic() - self.last_bridge > 5:
                self.state.update(uart=None, mk3="WAIT", mic=False, ports=[])
                self.command = None
            if self.state["mk3"] == "PENDING" and time.monotonic() - self.pending_at > 12:
                self.state.update(mk3="WAIT", error="MK3 명령 응답 시간 초과")
                self.command = None
            snapshot = {**self.state, "logs": list(self.logs)}
            if snapshot.get("result") is not None:
                snapshot["result"] = dict(snapshot["result"])
            if self.result_published is not None:
                snapshot["result_display_delay_ms"] = max(0, (time.monotonic() - self.result_published) * 1000)
            return snapshot

    def control(self, action):
        with self.lock:
            state = self.snapshot()
            if action == "start" and state["mk3"] == "READY" and state["mic"] and state["phase"] == "idle":
                self.state.update(result=None, error=None, phase="idle")
                self.segments.clear()
                self.capture_started = time.monotonic()
                self.capture_ended = None
                self.result_published = None
                self.command = "S"
            elif action == "stop" and state["mk3"] == "RECORDING":
                self.command = "E"
            else:
                raise ValueError("현재 상태에서 실행할 수 없는 명령입니다.")
            self.state["mk3"] = "PENDING"
            self.pending_at = time.monotonic()

    def bridge(self, data):
        with self.lock:
            self.last_bridge = time.monotonic()
            port = data.get("port")
            if port != self.state["uart"]:
                self.segments.clear()
                self.capture_started = None
                self.capture_ended = None
                self.model_load_us = None
                self.state.update(uart=port, mk3="WAIT", mic=False)
                self.command = None
            self.state["ports"] = data.get("ports", [])
            self.state["serial_error"] = data.get("error")
            for line in data.get("lines", []):
                self.parse_line(line)
            command, self.command = self.command, None
            return {key: self.state[key] for key in
                    ("llm", "api", "correction_llm", "correction_api")} | {"command": command}

    def parse_line(self, line):
        if not line.startswith("@MK3 "):
            return
        kind, _, body = line[5:].partition(" ")
        self.logs.append(re.sub(r"\s+load_us=-?\d+", "", line) if kind == "READY" else line)
        values = {}
        for key, raw in re.findall(r"(\w+)=(-?\d+)(?:\s|$)", body):
            values[key] = int(raw)
        if kind == "READY":
            load_us = values.get("load_us")
            if load_us is not None and load_us != self.model_load_us:
                logging.info("MK3 initial Whisper model load: %d us", load_us)
                self.model_load_us = load_us
            self.state.update(mk3=kind, mic=values.get("mic") == 1)
            self.segments.clear()
            self.capture_started = None
            self.capture_ended = None
        elif kind in {"BOOT", "LOADING", "FATAL"}:
            self.model_load_us = None
            self.state.update(mk3=kind, mic=False)
            self.segments.clear()
            if kind == "FATAL":
                self.state["error"] = body
        elif kind in {"RECORDING", "BUSY"}:
            self.state["mk3"] = kind
        elif kind == "CAPTURE":
            # MK3 emits CAPTURE at the end of both manual and time-limited recording.
            self.capture_ended = time.monotonic()
        elif kind == "ERROR":
            self.state["error"] = body
            self.segments.clear()
        elif kind == "TEXT":
            self.segments.append(body)
        elif kind == "PERF":
            text = "".join(self.segments).strip()
            self.segments.clear()
            if self.state["phase"] != "idle":
                self.logs.append("이전 발화 분석 중에 추가 UART 결과를 수신했습니다.")
                return
            self.result_number += 1
            self.result_published = None
            result = {"id": self.result_number, "text": text, "perf": values}
            self.state["result"] = result
            self.state.update(phase="correction", error=None)
            threading.Thread(target=self.analyze, args=(result, self.capture_started, self.capture_ended),
                             daemon=True).start()

    def correct(self, utterance_id, text, stages=None, *, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + PROCESSING_BUDGET
        if stages is None:
            stages = {}
        route = f"/utterances/{utterance_id}"
        if JAPANESE_TEXT.search(text):
            started = time.monotonic()
            try:
                judgment = request(self.api, route + "/judgment", {"learner_level": "N5"}, deadline=deadline)
            except TimeoutError as exc:
                logging.warning("Judgment timed out for utterance %d: %s", utterance_id, exc)
                return uncertain_correction(), None
            except (RuntimeError, OSError, ValueError) as exc:
                logging.warning("Judgment unavailable for utterance %d: %s", utterance_id, exc)
            else:
                latency = judgment.get("latency_ms")
                if isinstance(latency, (float, int)):
                    stages["judgment_transport"] = latency
                    stages["judgment_api_overhead"] = max(0, (time.monotonic() - started) * 1000 - latency)
                decision = judgment.get("decision")
                corrected = judgment.get("corrected_text") or ""
                violations = meaning_violations(text, corrected)
                if (decision not in {"acceptable", "needs_correction"}
                        or not JAPANESE_TEXT.search(corrected) or violations):
                    logging.warning("Judgment withheld for utterance %d: decision=%s, violations=%s, reason=%s",
                                    utterance_id, decision, violations, judgment.get("reason_ko"))
                    return uncertain_correction(judgment), None
                return {
                    "corrected_text": corrected, "is_correct": decision == "acceptable",
                    "error_types": judgment["error_types"], "model_name": judgment["model_name"],
                    "adapter_name": judgment["adapter_name"],
                }, {
                    "feedback_ko": judgment["reason_ko"] if decision == "needs_correction" else "자연스러운 문장입니다.",
                    "feedback_ja": japanese_feedback(judgment["edits"]) if decision == "needs_correction" else "自然な文です。",
                }
            finally:
                stages["judgment_http"] = (time.monotonic() - started) * 1000

        started = time.monotonic()
        try:
            result = request(self.api, route + "/analyze", {},
                             deadline=min(deadline, started + FALLBACK_BUDGET))
        except (RuntimeError, OSError, ValueError) as exc:
            logging.warning("RAG correction unavailable for utterance %d: %s", utterance_id, exc)
            return uncertain_correction(), None
        finally:
            stages["fallback_http"] = (time.monotonic() - started) * 1000
        corrected = result.get("corrected_text") or ""
        violations = meaning_violations(text, corrected)
        if (not result.get("confidence") or not isinstance(result.get("is_correct"), bool)
                or not JAPANESE_TEXT.search(corrected) or violations
                or {"fragment", "non_japanese_input"}.intersection(result.get("error_types") or [])):
            logging.warning("RAG result withheld for utterance %d: violations=%s, errors=%s, reason=%s",
                            utterance_id, violations, result.get("error_types"), result.get("feedback_ko"))
            return uncertain_correction(result), None
        return result, None

    def analyze(self, result, started, capture_ended=None):
        begin = time.monotonic()
        deadline = (capture_ended if capture_ended is not None else begin) + PROCESSING_BUDGET - DISPLAY_RESERVE
        stages = {}
        if started is not None:
            stages["recording_through_uart"] = (begin - started) * 1000
        if "samples" in result["perf"]:
            stages["audio"] = result["perf"]["samples"] / 16
        if "inference_us" in result["perf"]:
            stages["stt_inference"] = result["perf"]["inference_us"] / 1000
        try:
            stage = time.monotonic()
            if not result["text"]:
                logging.warning("Whisper returned an empty transcript")
                with self.lock:
                    result["analysis"] = uncertain_correction()
                return
            if self.session is None:
                self.session = request(self.api, "/sessions", {
                    "user_id": None, "topic": "ONSTT 전시 · 일본어 회화",
                }, deadline=deadline)["session_id"]
            stages["session"] = (time.monotonic() - stage) * 1000
            stage = time.monotonic()
            samples = result["perf"].get("samples")
            text = result["text"]
            utterance = request(self.api, "/utterances", {
                "session_id": self.session, "stt_text": text, "language": "ja",
                "duration": samples / 16000 if samples is not None else None,
                "sample_rate": 16000, "channels": 1, "stt_model": "MK3 Whisper Tiny (ja)",
            }, deadline=deadline)
            stages["utterance_save"] = (time.monotonic() - stage) * 1000
            utterance_id = utterance["utterance_id"]
            analysis, feedback = self.correct(utterance_id, text, stages, deadline=deadline - LOCAL_READING_RESERVE)
            elapsed = (time.monotonic() - begin) * 1000
            corrected = analysis.get("corrected_text") or text
            with self.lock:
                result.update(analysis={**analysis, **(feedback or {})}, correction_ms=elapsed)
                self.state["phase"] = "translation"
            stage = time.monotonic()
            vocab = self.retrieve_vocab(corrected)
            words = vocab["matched_words"]
            readings = {}
            for word in words:
                try:
                    readings[word["word"]] = hangul_reading(word["reading"])
                except ValueError:
                    continue
            stages["vocab"] = (time.monotonic() - stage) * 1000
            stage = time.monotonic()
            local_pronunciation, locations = self.reading.lookup(corrected, words, timeout=max(0, min(2, deadline - stage)))
            stages["offline_pronunciation"] = (time.monotonic() - stage) * 1000
            required_terms = {**locations, **{term: ko for term, ko in TIME_TERMS.items() if term in corrected}}
            with self.lock:
                result["words"] = words
                result["learning"] = {"pronunciation": local_pronunciation, "readings": readings}
            if not analysis.get("correction_uncertain"):
                self.learn(utterance_id, corrected, words, required_terms, result, stages, deadline)
            with self.lock:
                if capture_ended is not None:
                    self.result_published = time.monotonic()
                    result["total_ms"] = (self.result_published - capture_ended) * 1000
            if feedback is not None:
                stage = time.monotonic()
                try:
                    request(self.api, f"/performance/analysis/{utterance_id}",
                            {**analysis, **feedback, "vocab_context": vocab["vocab_context"]},
                            deadline=min(deadline, stage + 5))
                except (OSError, RuntimeError, ValueError) as exc:
                    logging.warning("Analysis persistence unavailable utterance=%d: %s", utterance_id, exc)
                finally:
                    stages["analysis_save_and_rag"] = (time.monotonic() - stage) * 1000
        except TimeoutError as exc:
            logging.warning("Exhibition processing expired: %s", exc)
            with self.lock:
                result.setdefault("analysis", uncertain_correction())
        except Exception:
            logging.exception("MK3 analysis failed")
            with self.lock:
                result.setdefault("analysis", uncertain_correction())
        finally:
            with self.lock:
                if capture_ended is not None and self.result_published is None:
                    self.result_published = time.monotonic()
                    result["total_ms"] = (self.result_published - capture_ended) * 1000
                result["processing_ms"] = (time.monotonic() - begin) * 1000
                result["stages_ms"] = {key: round(value, 2) for key, value in stages.items()}
                logging.info("exhibit latency: correction_ms=%s processing_ms=%.1f capture_end_to_result_ms=%s stages_ms=%s",
                             result.get("correction_ms"), result["processing_ms"], result.get("total_ms"),
                             result["stages_ms"])
                self.state["phase"] = "idle"

    def learn(self, utterance_id, text, words, required_terms, result, stages, deadline):
        pronunciation = result["learning"]["pronunciation"]
        translation = None
        began = time.monotonic()
        try:
            response = request(self.llm, "/v1/chat/completions",
                               learning_payload(text, words, required_terms=required_terms,
                                                translation_only=pronunciation is not None),
                               deadline=deadline)
            timing = response.get("timings") or {}
            usage = response.get("usage") or {}
            elapsed = (time.monotonic() - began) * 1000
            prefill, decode = timing.get("prompt_ms", 0), timing.get("predicted_ms", 0)
            stages.update(translation_prefill=prefill, translation_decode=decode,
                          translation_api_wait=max(0, elapsed - prefill - decode))
            logging.info("Learning request utterance=%d prompt_tokens=%s cached_tokens=%s output_tokens=%s elapsed_ms=%.1f",
                         utterance_id, usage.get("prompt_tokens"), timing.get("cache_n"),
                         usage.get("completion_tokens"), elapsed)
            details = json.loads(response["choices"][0]["message"]["content"])
            if not isinstance(details, dict):
                raise ValueError("Learning response is not an object")
            if pronunciation is None:
                try:
                    kana = details.get("kana")
                    validate_kana_runs(text, kana)
                    pronunciation = hangul_reading(kana)
                except (TypeError, ValueError) as exc:
                    logging.warning("Pronunciation rejected for utterance %d: %s", utterance_id, exc)
            candidate = details.get("translation")
            if not isinstance(candidate, str) or not re.search(r"[가-힣]", candidate):
                raise ValueError("Translation is not Korean")
            compact = "".join(candidate.split())
            if any("".join(term.split()) not in compact for term in required_terms.values()):
                raise ValueError("Translation omitted the required time or place")
            if NEGATION.search(text) and not KOREAN_NEGATION.search(candidate):
                raise ValueError("Translation lost the source negation")
            translation = candidate
        except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError) as exc:
            logging.warning("Learning result unavailable utterance=%d: %s", utterance_id, exc)
        finally:
            stages["translation_http"] = (time.monotonic() - began) * 1000
            with self.lock:
                result["learning"].update(pronunciation=pronunciation, translation=translation)
                if translation is None:
                    result["learning"]["translation_error"] = "번역을 표시할 수 없습니다."
                if pronunciation is None:
                    result["learning"]["pronunciation_error"] = "발음을 표시할 수 없습니다."


def serve(app, token):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status, data, mime="application/json; charset=utf-8"):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.headers.get("Host") != "127.0.0.1:8765":
                return self.send(403, {"error": "Invalid host"})
            if self.path == "/state":
                return self.send(200, app.snapshot())
            files = {
                "/": ("frontend/index.html", "text/html"),
                "/dashboard.css": ("frontend/dashboard.css", "text/css"),
                "/dashboard.js": ("frontend/dashboard.js", "text/javascript"),
                "/tools/STT_Test_Generator_JP.html": ("tools/STT_Test_Generator_JP.html", "text/html"),
            }
            if self.path not in files:
                return self.send(404, {"error": "경로를 찾을 수 없습니다."})
            path, mime = files[self.path]
            self.send(200, (ROOT / path).read_bytes(), mime + "; charset=utf-8")

        def do_POST(self):
            if self.headers.get("Host") != "127.0.0.1:8765":
                return self.send(403, {"error": "Invalid host"})
            native = hmac.compare_digest(self.headers.get("X-ONSTT-Bridge", ""), token)
            browser = self.headers.get("Origin") == "http://127.0.0.1:8765"
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError("Invalid request size")
                data = json.loads(self.rfile.read(size))
                if self.path == "/bridge" and native:
                    return self.send(200, app.bridge(data))
                if self.path == "/shutdown" and native:
                    self.send(200, {})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if self.path == "/record" and browser:
                    app.control(data["action"])
                    return self.send(200, {})
                return self.send(403, {"error": "허용되지 않은 요청입니다."})
            except (ValueError, TypeError, KeyError) as exc:
                self.send(400, {"error": str(exc)})

        def log_message(self, fmt, *args):
            if self.path not in {"/state", "/bridge"}:
                super().log_message(fmt, *args)

    return ThreadingHTTPServer(("127.0.0.1", 8765), Handler)


class Services:
    def __init__(self, app):
        self.app = app
        self.stop = threading.Event()
        self.children = []
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def update(self, key, message):
        logging.info("%s: %s", key, message)
        with self.app.lock:
            self.app.state[key] = message

    def ensure(self, key, base, command, cwd, env=None):
        if healthy(base):
            self.update(key, "실행 중 · 기존 서비스")
            return True
        self.update(key, "시작 중")
        try:
            with (ROOT / "logs" / f"{key}.log").open("ab") as log:
                child = subprocess.Popen(command, cwd=cwd, env=env, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
            self.children.append(child)
            deadline = time.monotonic() + 150
            while not self.stop.is_set() and time.monotonic() < deadline:
                if child.poll() is not None:
                    raise RuntimeError(f"종료 코드 {child.returncode}")
                if healthy(base):
                    self.update(key, "실행 중")
                    return True
                self.stop.wait(0.5)
            if self.stop.is_set():
                return False
            raise RuntimeError("Health check 시간 초과")
        except (OSError, RuntimeError) as exc:
            self.update(key, f"시작 실패 · {exc} · logs/{key}.log")
            return False

    def run(self):
        config = self.app.config
        backend = Path(config["wsl_backend"])
        qwen = backend / "models" / config["model"]
        adapter = backend / "models" / config["adapter"]
        llama = [config["llama_server"], "--model", str(qwen), "--lora", str(adapter),
                 "--alias", MODEL_ALIAS + "," + JUDGMENT_ALIAS, "--host", "127.0.0.1",
                 "--port", "1234", "--ctx-size", "8192", "--parallel", "2",
                 "--threads", str(config.get("llm_threads", 6)),
                 "--threads-batch", str(config.get("llm_batch_threads", 8)),
                 "--batch-size", "512", "--ubatch-size", "256", "--cache-ram", "256"]
        api = [str(backend / ".venv/bin/python"), "-m", "uvicorn", "main:app",
               "--host", "127.0.0.1", "--port", "8001"]
        env = dict(os.environ, JUDGMENT_ENABLED="true", JUDGMENT_MODEL="judgment-v02d")
        llm_ok = self.ensure("llm", LLM, llama, backend)
        if self.stop.is_set():
            return
        api_ok = self.ensure("api", API, api, backend, env)
        if self.stop.is_set():
            return
        correction_env = dict(env, ONSTT_CORRECTION_LLAMA=CORRECTION_LLM, JUDGMENT_SHADOW_ENABLED="false")
        correction_api = [str(backend / ".venv/bin/python"), "-m", "uvicorn", "backend_adapter:app",
                          "--app-dir", str(ROOT), "--host", "127.0.0.1", "--port", "8002"]
        self.app.api = CORRECTION_API
        correction_ok = self.ensure("correction_api", CORRECTION_API, correction_api, backend, correction_env)
        try:
            if not (llm_ok and correction_ok):
                raise RuntimeError("Judgment 서버 또는 전시 API가 응답하지 않습니다.")
            self.update("correction_llm", "시작 중")
            slots = request(LLM, "/slots", timeout=3)
            if len(slots) < 2:
                raise RuntimeError("전시 서버에 Judgment/발음 슬롯 두 개가 필요합니다.")
            warmed = request(CORRECTION_API, "/performance/warmup", {}, timeout=90)
            logging.info("Exhibition KV prefixes warmed: %s", warmed)
            self.update("correction_llm", "실행 중 · Judgment 캐시 준비")
        except (RuntimeError, OSError, ValueError) as exc:
            self.update("correction_llm", f"시작 실패 · {exc}")
        services = [("llm", LLM, llm_ok), ("api", API, api_ok),
                    ("correction_api", CORRECTION_API, correction_ok)]
        while not self.stop.wait(3):
            for key, base, initially_ok in services:
                ok = healthy(base)
                with self.app.lock:
                    status = self.app.state[key]
                    if ok and not status.startswith("실행 중"):
                        self.app.state[key] = "실행 중"
                    elif not ok and (initially_ok or status.startswith("실행 중")):
                        self.app.state[key] = f"응답 없음 · logs/{key}.log"

    def close(self):
        self.stop.set()
        self.thread.join()
        for child in reversed(self.children):
            if child.poll() is not None:
                continue
            try:
                os.killpg(child.pid, signal.SIGTERM)
                child.wait(timeout=8)
            except ProcessLookupError:
                pass
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token", required=True)
    args = parser.parse_args()
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO)
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    app = Exhibition(config)
    with serve(app, args.token) as server:
        services = Services(app)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
        try:
            server.serve_forever()
        finally:
            services.close()


if __name__ == "__main__":
    main()
