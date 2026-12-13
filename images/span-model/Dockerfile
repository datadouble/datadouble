# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

# The span-model server that a survey's builtin classifier starts (decision 181).
# It holds one GLiNER model's weights, tokenizer and configuration, and serves
# POST /classify on port 8080. It answers with offsets, kinds and scores, never
# text, and it never logs a request. The model is fetched at build time, so the
# server needs no network when it runs.

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG MODEL=knowledgator/gliner-pii-base-v1.0
ARG REVISION=61726e0ad791dcab3e29339bbec3ad42ded65641

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false \
    SPAN_MODEL=${MODEL} \
    SPAN_MODEL_DIR=/opt/model

# Every package is pinned by hash; torch's +cpu build comes from PyTorch's index.
COPY requirements.txt /opt/span-model/requirements.txt
RUN pip install --root-user-action=ignore --require-hashes --no-deps \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    -r /opt/span-model/requirements.txt

# Only the PyTorch weights, the tokenizer and the configuration: not the ONNX
# copies, which would triple the download.
RUN python -c "import os; from huggingface_hub import snapshot_download; \
snapshot_download(os.environ['SPAN_MODEL'], revision='${REVISION}', local_dir=os.environ['SPAN_MODEL_DIR'], \
allow_patterns=['pytorch_model.bin', 'gliner_config.json', 'tokenizer*', 'spm.model', 'special_tokens_map.json', 'added_tokens.json'])" \
    && printf '%s\n' "${SPAN_MODEL}" > "${SPAN_MODEL_DIR}/MODEL"

COPY server.py /opt/span-model/server.py
# Load the model once at build time so anything it fetches besides the files
# above, such as its backbone's configuration, is cached in the image.
RUN SPAN_MODEL_CHECK=1 python /opt/span-model/server.py \
    && chmod -R a+rX /opt/hf /opt/model
ENV HF_HUB_OFFLINE=1

USER 65534:65534
EXPOSE 8080
CMD ["python", "/opt/span-model/server.py"]
