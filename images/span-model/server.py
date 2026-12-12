# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A GLiNER span model behind POST /classify, for a survey's builtin classifier.

Request: ``{"texts": [...], "kinds": ["person", "address"]}``.
Answer: ``{"spans": [[{"start", "end", "kind", "score"}, ...], ...]}``, one list
per text, offsets into that text. No text ever goes back, and nothing is logged
but the server starting. GET /health answers with the model's name.

Long texts are read in windows of 230 words that overlap by 24, which kept the
model's recall in tests; overlapping finds of one kind are merged.
"""

import json
import os
import re
import sys
from collections.abc import Iterator, Sequence
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TypedDict

from gliner import GLiNER


class Found(TypedDict):
    """One span: offsets into the text, the kind, and the model's confidence."""

    start: int
    end: int
    kind: str
    score: float


# What each kind asks the model for. Asking for "location" as well keeps place names,
# such as states and counties, out of "person".
LABELS = {"person": "name", "address": "location address", "location": "location"}
WINDOW = int(os.environ.get("SPAN_MODEL_WINDOW", "230"))
OVERLAP = int(os.environ.get("SPAN_MODEL_OVERLAP", "24"))
THRESHOLD = float(os.environ.get("SPAN_MODEL_THRESHOLD", "0.3"))
BATCH = int(os.environ.get("SPAN_MODEL_BATCH", "4"))
PORT = int(os.environ.get("SPAN_MODEL_PORT", "8080"))
DIRECTORY = Path(os.environ.get("SPAN_MODEL_DIR", "/opt/model"))
# The model the image was built with, which /health reports: never an override.
NAME = (DIRECTORY / "MODEL").read_text(encoding="utf-8").strip()
WORD = re.compile(r"\S+")

model = GLiNER.from_pretrained(str(DIRECTORY))
model.eval()


def windows(text: str) -> Iterator[tuple[int, str]]:
    """Pieces of ``text`` of at most WINDOW words, overlapping by OVERLAP, with their offsets."""
    words = [(m.start(), m.end()) for m in WORD.finditer(text)]
    step = max(1, WINDOW - OVERLAP)
    start = 0
    while start < len(words):
        part = words[start : start + WINDOW]
        yield part[0][0], text[part[0][0] : part[-1][1]]
        if start + WINDOW >= len(words):
            break
        start += step


def merged(spans: list[Found]) -> list[Found]:
    """Overlapping spans of one kind as one span, with the higher score."""
    out: list[Found] = []
    for span in sorted(spans, key=lambda s: (s["kind"], s["start"])):
        last = out[-1] if out else None
        if last and last["kind"] == span["kind"] and span["start"] <= last["end"]:
            last["end"] = max(last["end"], span["end"])
            last["score"] = max(last["score"], span["score"])
        else:
            out.append(Found(**span))
    return out


def classify(texts: Sequence[str], kinds: Sequence[str]) -> list[list[Found]]:
    """Spans of ``kinds`` in each text, as offsets into it, kinds and scores."""
    wanted = [k for k in kinds if k in LABELS]
    back = {LABELS[k]: k for k in wanted}
    parts = [(i, offset, piece) for i, text in enumerate(texts) for offset, piece in windows(text)]
    found: list[list[Found]] = [[] for _ in texts]
    if parts and wanted:
        raw = model.inference(
            [piece for _, _, piece in parts],
            [LABELS[k] for k in wanted],
            threshold=THRESHOLD,
            batch_size=BATCH,
        )
        for (i, offset, _), entities in zip(parts, raw, strict=True):
            for e in entities:
                kind = back.get(e["label"])
                if kind is not None:
                    found[i].append(
                        {
                            "start": offset + int(e["start"]),
                            "end": offset + int(e["end"]),
                            "kind": kind,
                            "score": round(float(e["score"]), 4),
                        }
                    )
    return [merged(spans) for spans in found]


class Handler(BaseHTTPRequestHandler):
    """GET /health and POST /classify; it never logs or echoes a request."""

    def _send(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """The model's name and the kinds it finds."""
        if self.path == "/health":
            self._send(200, {"model": NAME, "kinds": sorted(LABELS)})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        """Spans for each text in the request."""
        if self.path != "/classify":
            self._send(404, {"error": "not found"})
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            texts, kinds = body["texts"], body["kinds"]
            spans = classify([str(t) for t in texts], [str(k) for k in kinds])
        except Exception:
            self._send(400, {"error": "bad request"})
            return
        self._send(200, {"spans": spans})

    def log_message(self, format: str, *args: object) -> None:
        """Nothing: a request line could carry a value."""


if __name__ == "__main__":
    if os.environ.get("SPAN_MODEL_CHECK"):
        print(classify(["Call Jane Doe at 12 Main Street."], ["person", "address"]))
        sys.exit(0)
    print(f"span-model server for {NAME} on port {PORT}", flush=True)
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
