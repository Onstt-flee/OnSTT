"use strict";

const byId = id => document.getElementById(id);
const put = (id, value) => { byId(id).textContent = value ?? "—"; };
const metrics = [
  ["추론", "inference_us", 1e6, " s"], ["입력 음성", "samples", 16000, " s"],
  ["RTF", "rtf_x1000", 1000, ""], ["CPU 코어", "cores", 1, ""],
  ["Encoder", "encoder_us", 1e6, " s"], ["Decoder", "decoder_us", 1e6, " s"],
  ["문장 교정", "correction_ms", 1000, " s"],
  ["전체 처리", "total_ms", 1000, " s"],
];
const activity = {
  WAIT: "MK3 연결 대기", BOOT: "Raspberry Pi 부팅 중", LOADING: "Whisper 모델 로딩 중",
  READY: "녹음 준비 완료", RECORDING: "녹음 중 · 최대 15초", BUSY: "음성 인식 중",
  PENDING: "MK3 응답 대기", FATAL: "MK3 오류",
};
let saved = {};
try { saved = JSON.parse(localStorage.getItem("onstt-exhibition-words") || "{}") || {}; } catch {}
let showSaved = false, currentWords = [], wordSignature, commandError, recordingRequest = false;
let displayedResultId, displayedTotal;

for (const [label, key] of metrics) {
  const wrapper = document.createElement("div");
  wrapper.className = "metric";
  const title = document.createElement("span");
  title.textContent = label;
  const value = document.createElement("strong");
  value.id = key;
  wrapper.append(title, value);
  byId("metrics").append(wrapper);
}

function renderWords() {
  const list = byId("words");
  const words = showSaved ? Object.values(saved) : currentWords;
  list.replaceChildren();
  for (const word of words) {
    const li = document.createElement("li");
    const text = document.createElement("div");
    const jp = document.createElement("strong");
    jp.lang = "ja";
    jp.textContent = word.word;
    const detail = document.createElement("small");
    detail.textContent = [word.reading, word.pronunciation, word.meaning].filter(Boolean).join(" · ");
    text.append(jp, detail);
    const button = document.createElement("button");
    const key = JSON.stringify([word.word, word.reading]);
    button.textContent = Object.hasOwn(saved, key) ? "삭제" : "저장";
    button.onclick = () => {
      if (Object.hasOwn(saved, key)) delete saved[key];
      else saved[key] = word;
      try { localStorage.setItem("onstt-exhibition-words", JSON.stringify(saved)); }
      catch { commandError = "브라우저에 단어장을 저장할 수 없습니다."; }
      renderWords();
    };
    li.append(text, button);
    list.append(li);
  }
  if (!words.length) {
    const li = document.createElement("li");
    li.textContent = showSaved ? "저장한 단어가 없습니다." : "인식한 문장의 단어가 여기에 표시됩니다.";
    list.append(li);
  }
}

function render(state) {
  const result = state.result ?? {};
  const analysis = result.analysis ?? {};
  const learning = result.learning ?? {};
  const statuses = [
    ["Raspberry Pi 5", state.mk3 !== "WAIT", state.mk3 !== "WAIT" ? "응답" : "대기"],
    ["UART", !!state.uart, state.uart || "탐색 중"],
    ["MK3", state.mk3 === "READY", activity[state.mk3]],
    ["FastAPI", state.api.startsWith("실행 중"), state.api],
    ["LLM", state.llm.startsWith("실행 중"), state.llm],
    ["교정 LLM", state.correction_llm.startsWith("실행 중"), state.correction_llm],
    ["교정 API", state.correction_api.startsWith("실행 중"), state.correction_api],
  ];
  const connections = byId("connections");
  const statusText = statuses.map(([label, , value]) => label + " · " + value);
  if (connections.dataset.status !== statusText.join("|")) {
    connections.dataset.status = statusText.join("|");
    connections.replaceChildren(...statuses.map(([, ok], index) => {
      const span = document.createElement("span");
      span.className = "pill" + (ok ? " ok" : "");
      span.textContent = statusText[index];
      return span;
    }));
  }
  let message = activity[state.mk3];
  if (state.phase === "correction") message = "AI 문장 교정 중";
  else if (state.phase === "translation") message = "발음과 번역 생성 중";
  else if (state.mk3 === "READY" && !state.mic) message = "MK3 마이크 사용 불가";
  if (byId("activity").textContent !== message) put("activity", message);
  byId("start").disabled = recordingRequest || !(state.mk3 === "READY" && state.mic && state.phase === "idle" &&
    state.correction_api.startsWith("실행 중") && state.correction_llm.startsWith("실행 중"));
  byId("stop").disabled = recordingRequest || state.mk3 !== "RECORDING";
  const error = commandError || state.error || state.serial_error;
  byId("error").hidden = !error;
  if (error && byId("error").textContent !== error) put("error", error);
  if (result.id !== displayedResultId || !Number.isFinite(displayedTotal)) {
    displayedResultId = result.id;
    displayedTotal = Number.isFinite(result.total_ms)
      ? result.total_ms + (state.result_display_delay_ms ?? 0) : undefined;
  }
  const values = {...result.perf, ...result, total_ms: displayedTotal};
  for (const [, key, divisor, suffix] of metrics) {
    const value = values[key];
    put(key, Number.isFinite(value) ? (value / divisor).toFixed(divisor > 1 ? 3 : 0) + suffix : "—");
  }
  put("transcript", result.text);
  put("corrected", analysis.corrected_text);
  put("feedback-ko", analysis.feedback_ko);
  put("feedback-ja", analysis.feedback_ja ?? "");
  put("pronunciation", learning.pronunciation ?? learning.pronunciation_error);
  put("translation", learning.translation ?? learning.translation_error);
  put("logs", (state.logs || []).join("\n"));
  const words = (result.words || []).map(word => ({
    ...word, pronunciation: typeof learning.readings?.[word.word] === "string" ? learning.readings[word.word] : "",
  }));
  const signature = JSON.stringify(words);
  if (signature !== wordSignature) {
    wordSignature = signature;
    currentWords = words;
    if (!showSaved) renderWords();
  }
}

async function poll() {
  try {
    const response = await fetch("/state", {cache: "no-store"});
    if (!response.ok) throw new Error("상태 조회 실패");
    render(await response.json());
  } catch {
    put("activity", "대시보드 서버 연결 대기");
    byId("start").disabled = byId("stop").disabled = true;
  } finally { setTimeout(poll, 450); }
}
async function record(action) {
  if (recordingRequest) return;
  recordingRequest = true;
  commandError = null;
  byId(action).disabled = true;
  try {
    const res = await fetch("/record", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({action}),
    });
    if (!res.ok) throw new Error((await res.json()).error);
  } catch (error) { commandError = error.message; }
  finally { recordingRequest = false; }
}
byId("start").onclick = () => record("start");
byId("stop").onclick = () => record("stop");

function recordingShortcut(event) {
  if (event.code !== "Space" || event.defaultPrevented || event.isComposing ||
      event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const control = event.target.closest?.("button, a, input, select, textarea, summary, [contenteditable], [role=button]");
  if (control && control !== byId("start") && control !== byId("stop")) return;
  event.preventDefault();
  if (event.repeat || recordingRequest) return;
  if (!byId("stop").disabled) record("stop");
  else if (!byId("start").disabled) record("start");
}
document.addEventListener("keydown", recordingShortcut);
const generator = byId("generator");
function bindGeneratorShortcut() {
  generator.contentDocument?.addEventListener("keydown", recordingShortcut);
}
generator.addEventListener("load", bindGeneratorShortcut);
bindGeneratorShortcut();
byId("saved-toggle").onclick = () => {
  showSaved = !showSaved;
  byId("saved-toggle").setAttribute("aria-pressed", showSaved);
  byId("saved-toggle").textContent = showSaved ? "검색 결과" : "저장한 단어";
  renderWords();
};
byId("fullscreen").onclick = async () => {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch (error) { commandError = error.message; }
};
document.addEventListener("fullscreenchange", () => put("fullscreen", document.fullscreenElement ? "전체 화면 종료" : "전체 화면"));
poll();
