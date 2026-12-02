"""Run the existing backend with a dedicated correction endpoint."""
import os
import sys
from functools import partial

sys.path.insert(0, os.getcwd())

from analyzer import llm_client, pipeline
from main import app

pipeline.call_llm = partial(
    llm_client.call_llm,
    endpoint=os.environ["ONSTT_CORRECTION_LLAMA"] + "/v1/chat/completions",
    model_name=llm_client.DEFAULT_MODEL_NAME,
)
