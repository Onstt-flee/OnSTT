import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import Exhibition, RECORD_AGAIN
from japanese_reading import JapaneseReading
from model_tasks import KOREAN_NEGATION, changes_tense, japanese_feedback
from pronunciation import hangul_reading, validate_kana_runs


class Mk3FlowTest(unittest.TestCase):
    def setUp(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text())
        self.app = Exhibition(config)
        self.exchange("@MK3 READY mic=1 load_us=29792270")

    def exchange(self, *lines, port="COM7"):
        return self.app.bridge({"port": port, "lines": lines})

    def test_multisegment_utterance_and_metrics(self):
        def fake_request(base, route, data=None, **kwargs):
            if route == "/sessions":
                return {"session_id": 17}
            if route == "/utterances":
                self.assertEqual(data["language"], "ja")
                self.assertEqual(data["stt_text"], "毎朝パンを食べます。")
                self.assertEqual(data["duration"], 2.5)
                return {"utterance_id": 31}
            if route == "/utterances/31/judgment":
                return {"decision": "acceptable", "corrected_text": "毎朝パンを食べます。",
                        "error_types": [], "reason_ko": "자연스럽습니다.",
                        "model_name": "judgment-v02d", "adapter_name": "judgment"}
            if route == "/performance/analysis/31":
                self.assertTrue(data["is_correct"])
                return {"id": 42}
            if route == "/v1/chat/completions":
                state = self.app.snapshot()
                self.assertEqual(state["phase"], "translation")
                self.assertEqual(state["result"]["analysis"]["corrected_text"], "毎朝パンを食べます。")
                self.assertEqual(data["id_slot"], 1)
                self.assertEqual(data["lora"][0]["scale"], 0.0)
                self.assertNotIn("original", data["messages"][-1]["content"])
                return {"choices": [{"message": {"content": json.dumps({
                    "kana": "まいあさ ぱんお たべます",
                    "translation": "매일 아침 빵을 먹습니다.",
                })}}]}
            self.fail(f"unexpected path {route}")

        self.app.control("start")
        self.app.capture_started = time.monotonic() - 30
        self.assertEqual(self.exchange()["command"], "S")
        self.exchange("@MK3 RECORDING")
        self.app.control("stop")
        self.assertEqual(self.exchange()["command"], "E")
        from threading import Thread
        workers = []

        def worker(*args, **kwargs):
            workers.append(Thread(*args, **kwargs))
            return workers[-1]

        with patch("server.request", side_effect=fake_request), patch("server.threading.Thread", side_effect=worker):
            self.exchange("@MK3 CAPTURE samples=40000 reason=stop", "@MK3 BUSY",
                          "@MK3 TEXT 毎朝パンを", "@MK3 TEXT 食べます。",
                          "@MK3 PERF samples=40000 cores=4 inference_us=800000 encoder_us=600000 "
                          "decoder_us=100000 rtf_x1000=320 heap_low=323400000",
                          "@MK3 READY mic=1 load_us=29792270")
            self.assertEqual(len(workers), 1)
            workers[0].join(5)
            self.assertFalse(workers[0].is_alive())
            with self.app.lock:
                self.assertEqual(self.app.state["result"]["learning"]["translation"], "매일 아침 빵을 먹습니다.")
                self.assertEqual(self.app.state["result"]["perf"]["rtf_x1000"], 320)
                self.assertGreater(self.app.state["result"]["total_ms"], 0)
                self.assertLess(self.app.state["result"]["total_ms"], 5000)
                self.assertGreater(self.app.state["result"]["stages_ms"]["recording_through_uart"], 29000)

    def test_ready_logs_model_load_only_internally(self):
        with self.assertLogs(level="INFO") as logs:
            self.exchange("@MK3 READY mic=1 load_us=112233")
            self.exchange("@MK3 READY mic=1 load_us=112233")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("112233", logs.output[0])
        state = self.app.snapshot()
        self.assertNotIn("load_us", state)
        self.assertNotIn("load_us", " ".join(state["logs"]))

    def test_phonetic_kana_to_hangul(self):
        self.assertEqual(hangul_reading("おみずお いっぱい ください"), "오미즈오 잇파이 쿠다사이")
        self.assertEqual(hangul_reading("がっこう"), "갓코우")
        validate_kana_runs("紅茶を飲みました。", "こうちゃお のみました。")
        with self.assertRaises(ValueError):
            validate_kana_runs("紅茶を飲みました。", "こうちゃお のみます。")
        with self.assertRaises(ValueError):
            hangul_reading("水をください")

    def test_judgment_abstention_requests_another_recording_without_rag(self):
        original = "これはどれですか。"
        with patch("server.request", return_value={
            "decision": "insufficient_evidence", "corrected_text": original,
            "model_name": "judgment-v02d", "adapter_name": "judgment",
        }) as request:
            analysis, feedback = self.app.correct(1, original)
        self.assertIsNone(feedback)
        self.assertIsNone(analysis["corrected_text"])
        self.assertEqual(analysis["feedback_ko"], RECORD_AGAIN)
        request.assert_called_once()

    def test_stt_misrecognition_rag_timeout_publishes_partial_result_once(self):
        original = "昨日は駅で天気を電車しました。"
        result = {"text": original, "perf": {}}
        began = time.monotonic()
        with (patch.object(self.app.reading, "lookup", return_value=("키노오와 에키데", {})),
              patch("server.request", side_effect=[
                  {"session_id": 1}, {"utterance_id": 33},
                  RuntimeError("Judgment unavailable"),
                  TimeoutError("RAG deadline exceeded"),
              ]) as request):
            self.app.analyze(result, None, began - 2)
        calls = request.call_args_list
        self.assertEqual([call.args[1] for call in calls],
                         ["/sessions", "/utterances", "/utterances/33/judgment", "/utterances/33/analyze"])
        self.assertLess(calls[-1].kwargs["deadline"] - began, 10.1)
        self.assertEqual(result["text"], original)
        self.assertIsNone(result["analysis"]["corrected_text"])
        self.assertEqual(result["analysis"]["feedback_ko"], RECORD_AGAIN)
        self.assertEqual(result["learning"]["pronunciation"], "키노오와 에키데")
        self.assertNotIn("translation", result["learning"])
        self.assertLess(result["total_ms"], 15000)
        self.assertEqual(self.app.snapshot()["phase"], "idle")
        self.app.control("start")
        self.assertEqual(self.exchange()["command"], "S")

    def test_judgment_timeout_does_not_start_another_correction(self):
        original = "今日駅で雨ご飯に行きます。"
        with patch("server.request", side_effect=TimeoutError) as request:
            analysis, _ = self.app.correct(1, original)
        request.assert_called_once()
        self.assertIsNone(analysis["corrected_text"])
        self.assertTrue(analysis["correction_uncertain"])

    def test_negative_past_copula_uses_model_response(self):
        original = "昔は医者じゃないですでした。"
        corrected = "昔は医者ではなかったです。"
        with patch("server.request", return_value={
            "decision": "needs_correction", "corrected_text": corrected,
            "error_types": ["copula_conjugation"], "model_name": "judgment-v02d",
            "adapter_name": "judgment", "reason_ko": "활용을 고쳤습니다.",
            "edits": [{"source": "じゃないですでした", "replacement": "ではなかったです"}],
        }) as request:
            analysis, _ = self.app.correct(33, original)
        self.assertEqual(analysis["corrected_text"], corrected)
        request.assert_called_once()

    def test_rag_rejects_changed_place_after_judgment_failure(self):
        with patch("server.request", side_effect=[
            RuntimeError("Judgment unavailable"),
            {"corrected_text": "大阪に行きます。", "is_correct": False, "confidence": 0.9},
        ]) as request:
            analysis, _ = self.app.correct(1, "京都に行きます。")
        self.assertEqual(request.call_count, 2)
        self.assertIsNone(analysis["corrected_text"])
        self.assertEqual(analysis["feedback_ko"], RECORD_AGAIN)

    def test_confident_rag_result_retains_feedback_after_judgment_failure(self):
        rag = {"corrected_text": "公園で走ります。", "is_correct": False, "confidence": 0.9,
               "feedback_ko": "조사를 수정했습니다."}
        with patch("server.request", side_effect=[RuntimeError("Judgment unavailable"), rag]):
            self.assertEqual(self.app.correct(1, "公園を走ります。"), (rag, None))

    def test_tense_and_korean_negative_copula(self):
        self.assertTrue(changes_tense("私は学生ではありませんでした。", "私は学生ではありません。"))
        self.assertFalse(changes_tense("昨日、学校に行きます。", "昨日、学校に行きました。"))
        for sentence in ("저는 학생이 아닙니다.", "저는 학생이 아니었습니다.", "저는 학생이 아닌 사람입니다."):
            self.assertIsNotNone(KOREAN_NEGATION.search(sentence))
        self.assertIsNone(KOREAN_NEGATION.search("저는 학생입니다."))

    def test_translation_failure_preserves_valid_model_pronunciation(self):
        translation = {"choices": [{"message": {"content": json.dumps({
            "kana": "わたしわ きょうとえ いきません",
            "translation": "저는 도쿄에 갑니다.",
        })}}]}
        original = "私は京都へ行きません。"
        result = {"text": original, "perf": {}}
        with (patch.object(self.app.reading, "lookup", return_value=(None, {"京都": "교토"})),
              patch("server.request", side_effect=[
                  {"session_id": 1}, {"utterance_id": 33},
                  {"decision": "acceptable", "corrected_text": original, "error_types": [],
                   "model_name": "judgment-v02d", "adapter_name": "judgment"},
                  translation, {"id": 4},
              ]) as request):
            self.app.analyze(result, None, time.monotonic())
        self.assertEqual(result["analysis"]["corrected_text"], original)
        self.assertEqual(result["learning"]["pronunciation"], "와타시와 쿄우토에 이키마센")
        self.assertIn("translation_error", result["learning"])
        self.assertGreater(result["total_ms"], 0)
        self.assertFalse(self.app.snapshot().get("error"))
        learning_calls = [call for call in request.call_args_list if call.args[1] == "/v1/chat/completions"]
        self.assertEqual(len(learning_calls), 1)
        payload = json.loads(learning_calls[0].args[2]["messages"][-1]["content"])
        self.assertEqual(payload["required_terms"], {"京都": "교토"})

    def test_japanese_feedback_uses_actual_edits(self):
        self.assertEqual(japanese_feedback([{"source": "を", "replacement": "に"}]),
                         "「を」を「に」に修正しました。")

    def test_judgment_cannot_reverse_negation(self):
        original = "明日は学校へ行きません。"
        with patch("server.request", return_value={
            "decision": "needs_correction", "corrected_text": "明日は学校へ行きます。",
            "model_name": "judgment-v02d", "adapter_name": "judgment",
        }):
            analysis, feedback = self.app.correct(1, original)
        self.assertIsNone(analysis["corrected_text"])
        self.assertIsNone(analysis["is_correct"])
        self.assertIsNone(feedback)
        self.assertEqual(analysis["feedback_ko"], RECORD_AGAIN)

    def test_mecab_output_groups_prefix_particle_and_counter(self):
        output = (
            "お\t接頭詞,名詞接続,*,*,*,*,お,オ,オ\n"
            "水\t名詞,一般,*,*,*,*,水,ミズ,ミズ\n"
            "を\t助詞,格助詞,一般,*,*,*,を,ヲ,ヲ\n"
            "一杯\t副詞,一般,*,*,*,*,一杯,イッパイ,イッパイ\n"
            "ください\t動詞,自立,*,*,五段・ラ行特殊,命令ｉ,くださる,クダサイ,クダサイ\n"
            "EOS\n"
        )
        self.assertEqual(hangul_reading(JapaneseReading.groups(output, {})), "오미즈오 잇파이 쿠다사이")

    def test_disconnect_clears_unsent_command(self):
        self.app.control("start")
        self.assertIsNone(self.exchange(port=None)["command"])
        self.assertEqual(self.app.snapshot()["mk3"], "WAIT")
        self.assertFalse(self.app.snapshot()["mic"])

    def test_mk3_failure_preserves_error_after_ready(self):
        self.exchange("@MK3 ERROR no_mic_signal_or_short_recording", "@MK3 READY mic=1 load_us=5")
        state = self.app.snapshot()
        self.assertEqual(state["mk3"], "READY")
        self.assertEqual(state["error"], "no_mic_signal_or_short_recording")
        self.assertIsNone(state.get("result"))


if __name__ == "__main__":
    unittest.main()
