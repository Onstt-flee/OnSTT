"""Reuse the existing FastAPI application and give the exhibit its own model slots."""
import os
import sys
from contextvars import ContextVar
import json
import logging
import time

sys.path.insert(0, os.getcwd())

from fastapi import Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

import crud
import main
from analyzer import llm_client, pipeline
from analyzer.error_retriever import retrieve_error_patterns
from analyzer.example_retriever import retrieve_examples
from analyzer.grammar_retriever import retrieve_grammar_rules
from analyzer.judgment_service import run_judgment
from analyzer.rule_filter import validate_input
from analyzer.sentence_classifier import classify_sentence
from database import get_db
from evaluation.judgment.runner import PROMPT_VERSION_V2, build_request, call_endpoint
from deadline_http import DEADLINE_HEADER, FALLBACK_BUDGET, PROCESSING_BUDGET, open_until
from model_tasks import JUDGMENT_ALIAS, JUDGMENT_SLOT, LEARNING_SLOT, learning_payload
from server import request

app = main.app
llama = os.environ["ONSTT_CORRECTION_LLAMA"]
chat_route = "/v1/chat/completions"
request_deadline = ContextVar("request_deadline", default=float("inf"))


@app.middleware("http")
async def bound_correction(request, call_next):
    if request.method != "POST" or not request.url.path.startswith("/utterances/"):
        return await call_next(request)
    budgets = {"analyze": FALLBACK_BUDGET, "judgment": PROCESSING_BUDGET}
    budget = budgets.get(request.url.path.rsplit("/", 1)[-1])
    if budget is None:
        return await call_next(request)
    limit = time.monotonic() + budget
    try:
        deadline = min(limit, float(request.headers.get(DEADLINE_HEADER, limit)))
    except ValueError:
        deadline = limit
    token = request_deadline.set(deadline)
    try:
        return await call_next(request)
    finally:
        request_deadline.reset(token)


def judgment_transport(*, request_body, **kwargs):
    def opener(req, *, timeout):
        return open_until(req, min(request_deadline.get(), time.monotonic() + timeout))

    response = call_endpoint(request_body={**request_body, "cache_prompt": True, "id_slot": JUDGMENT_SLOT},
                             opener=opener, **kwargs)
    if response["transport_success"]:
        timings = json.loads(response["raw_response"]).get("timings") or {}
        usage = response.get("usage") or {}
        prefill, decode = timings.get("prompt_ms", 0), timings.get("predicted_ms", 0)
        logging.getLogger("uvicorn.error").info(
            "Judgment timing: wall_ms=%.1f prefill_ms=%.1f decode_ms=%.1f api_wait_ms=%.1f cached_tokens=%s prompt_tokens=%s output_tokens=%s",
            response["latency_ms"], prefill, decode,
            max(0, response["latency_ms"] - prefill - decode), timings.get("cache_n"),
            usage.get("prompt_tokens"), usage.get("completion_tokens"),
        )
    return response


# Preserve the existing judgment contract and persistence, with slot pinning.
def run_exhibit_judgment(text, **kwargs):
    attempted = False

    def transport(**request):
        nonlocal attempted
        if attempted:
            return {"transport_success": False, "error": "Judgment contract retry skipped for exhibition"}
        attempted = True
        return judgment_transport(**request)

    return run_judgment(text, endpoint=llama + chat_route, transport=transport, **kwargs)


main.run_judgment = run_exhibit_judgment


def legacy_correction(prompt):
    try:
        response = request(llama, chat_route, {
            "model": llm_client.DEFAULT_MODEL_NAME, "temperature": 0.2, "max_tokens": 512,
            "id_slot": LEARNING_SLOT, "cache_prompt": True, "lora": [{"id": 0, "scale": 0.0}],
            "messages": [
                {"role": "system", "content": "You are a strict Japanese sentence correction assistant. Return only valid JSON."},
                {"role": "user", "content": prompt},
            ],
        }, deadline=min(request_deadline.get(), time.monotonic() + FALLBACK_BUDGET))
        return {"success": True, "raw_text": response["choices"][0]["message"]["content"],
                "model_name": llm_client.DEFAULT_MODEL_NAME, "adapter_name": None, "error": None}
    except Exception as exc:
        return {"success": False, "error": str(exc), "model_name": llm_client.DEFAULT_MODEL_NAME}


pipeline.call_llm = legacy_correction


class ExhibitAnalysis(BaseModel):
    corrected_text: str
    is_correct: bool | None
    error_types: list[str]
    feedback_ko: str | None = None
    feedback_ja: str | None = None
    vocab_context: str = ""
    model_name: str
    adapter_name: str | None = None


@app.post("/performance/warmup")
def warmup():
    learning = request(llama, chat_route, learning_payload("おはようございます。", max_tokens=1, translation_only=True))
    payload = build_request({"text": "こんにちは。", "context": None, "learner_level": "N5"},
                            JUDGMENT_ALIAS, prompt_version=PROMPT_VERSION_V2, max_tokens=1)
    payload.update(id_slot=JUDGMENT_SLOT, cache_prompt=True)
    judgment = request(llama, chat_route, payload)
    began = time.monotonic()
    retrieve_examples("今日はいい天気です。")
    return {"judgment": judgment.get("usage"), "learning": learning.get("usage"),
            "rag_warmup_ms": round((time.monotonic() - began) * 1000, 1)}


@app.post("/performance/analysis/{utterance_id}")
def save_analysis(utterance_id: int, value: ExhibitAnalysis, db: Session = Depends(get_db)):
    utterance = crud.get_utterance(db, utterance_id)
    if utterance is None:
        raise HTTPException(status_code=404, detail="Utterance not found")
    text = utterance.processed_text or utterance.normalized_text or utterance.stt_text
    validated = validate_input(text)
    normalized = validated["normalized_text"]
    classification = classify_sentence(normalized, is_valid=validated["is_valid"])
    primary = classification["primary_type"]
    data = {
        **value.model_dump(), **classification,
        "grammar_context": retrieve_grammar_rules(normalized, sentence_type=primary)["grammar_context"],
        "error_context": retrieve_error_patterns(normalized, primary_type=primary)["error_context"],
        "example_context": retrieve_examples(normalized)["example_context"],
    }
    row = crud.create_analysis(db, utterance_id, data)
    return {"id": row.id}
