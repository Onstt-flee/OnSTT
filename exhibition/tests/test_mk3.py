import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import Exhibition
from pronunciation import hangul_reading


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
            if route == "/utterances/31/analyze":
                return {"corrected_text": "毎朝パンを食べます。"}
            if route == "/v1/chat/completions":
                self.assertEqual(self.app.snapshot()["phase"], "translation")
                return {"choices": [{"message": {"content": json.dumps({
                    "kana": "まいあさ ぱんお たべます",
                    "translation": "매일 아침 빵을 먹습니다.",
                })}}]}
            self.fail(f"unexpected path {route}")

        self.app.control("start")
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
            self.exchange("@MK3 BUSY", "@MK3 TEXT 毎朝パンを", "@MK3 TEXT 食べます。",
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

    def test_phonetic_kana_to_hangul(self):
        self.assertEqual(hangul_reading("おみずお いっぱい ください"), "오미즈오 잇파이 쿠다사이")
        self.assertEqual(hangul_reading("がっこう"), "갓코우")
        with self.assertRaises(ValueError):
            hangul_reading("水をください")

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
