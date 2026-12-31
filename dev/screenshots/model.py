# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""A stand-in judge model for the screenshots' demo survey.

It speaks just enough of the OpenAI-compatible API (``GET /models`` and
``POST /chat/completions``) for ``datadouble survey`` and a refine session to
use it as kind ``openai``. Its verdicts come from the table below rather than
from reading values, so every run of the screenshots shows the same survey,
and its examples are invented here.
"""

import contextlib
import json
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pydantic import BaseModel, ValidationError

MODEL = "demo/judge"

VERDICTS: Mapping[str, tuple[str, float, str]] = {
    "customers.name": ("person", 0.97, "Values are given and family names of individuals"),
    "customers.email": ("email", 0.99, "Values are addresses at many different domains"),
    "customers.phone": ("phone_number", 0.95, "Values are dialable numbers with country codes"),
    "customers.notes": ("free_text", 0.62, "Staff notes that sometimes name people and contacts"),
    "orders.shipping_address": ("address", 0.93, "Values are street addresses with postcodes"),
    "orders_backup_2023.shipping_address": (
        "address",
        0.93,
        "Values are street addresses with postcodes",
    ),
    "reviews.body": ("free_text", 0.55, "Customers' own words, which may mention themselves"),
    "vendors.contact_phone": ("phone_number", 0.71, "Numbers that look like business lines"),
    "events.ip_address": ("ip_address", 0.98, "Values are IPv4 addresses"),
    "events.payload": ("none", 0.6, "A JSON document whose personal parts are its paths"),
    "import_log.contents": ("none", 0.94, "Price lists: product codes, names and prices"),
    "events.payload$.user.ip": ("ip_address", 0.94, "Values are IPv4 addresses"),
}
"""What the judge says, with its reason, by ``table.column`` and JSON path."""
NOTHING = ("none", 0.9, "Codes, counts and labels that say nothing about a person")
"""What the judge says about anything else."""

TIES: Mapping[str, tuple[str, str]] = {
    "orders.customer_id": ("part", "A customer's orders are what the application shows for them."),
    "order_items.order_id": ("part", "An order isn't complete without its items."),
    "order_items.product_id": ("mention", "An item only names the product that was bought."),
    "products.category_id": ("mention", "A product names its category, which holds many others."),
    "reviews.product_id": ("part", "The product page shows its reviews."),
    "reviews.customer_id": ("mention", "A review names who wrote it."),
    "orders_backup_2023.customer_id": ("record", "An old copy of the orders, which nothing reads."),
}
"""What a row is to the row it refers to, with the judge's reason, by ``table.column``."""

EXAMPLES: Mapping[str, tuple[str, ...]] = {
    "free_text": (
        "Called on Tuesday, asked us to email jo.example@example.com about the refund.",
        "Leave parcels with the neighbour, Sam Example, if nobody answers.",
        "Prefers a call at 555-0123 after six.",
        "Gift for Robin, wrap it and leave out the receipt.",
    ),
    "person": ("Robin Example", "Sam Sample", "Jo Placeholder"),
    "email": ("robin.example@example.com", "sam@example.org"),
    "phone_number": ("555-0199", "555-0123"),
    "address": ("12 Sample Street, Exampleton", "4 Demo Court, Testville"),
    "ip_address": ("192.0.2.44", "198.51.100.7"),
}
"""Invented examples by kind, handed out in turn."""

_handed: dict[str, int] = {}


def _example(content: str) -> str:
    kind = next((k for k in EXAMPLES if k in content), "free_text")
    turn = _handed.get(kind, 0)
    _handed[kind] = turn + 1
    return EXAMPLES[kind][turn % len(EXAMPLES[kind])]


class _Message(BaseModel):
    content: str


class _Schema(BaseModel):
    name: str


class _Format(BaseModel):
    json_schema: _Schema


class _Request(BaseModel):
    """The part of a chat completion request the stand-in reads; the rest is ignored."""

    messages: list[_Message]
    response_format: _Format | None = None


class _Column(BaseModel):
    name: str
    json_paths: list[str] = []


class _Table(BaseModel):
    table: str
    columns: list[_Column]


class _Reference(BaseModel):
    column: str
    parent: str


class _Referring(BaseModel):
    """A question about a table's references; the rest of it is ignored."""

    table: str
    references: list[_Reference]


class _Script(BaseModel):
    script: str
    columns: list[str]


def _verdicts(question: _Table) -> dict[str, object]:
    table = question.table.rsplit(".", 1)[-1]
    answers = [
        {
            "column": column.name,
            "path": path,
            "kind": kind,
            "confidence": confidence,
            "reason": reason,
        }
        for column in question.columns
        for path in ["", *column.json_paths]
        for kind, confidence, reason in [VERDICTS.get(f"{table}.{column.name}{path}", NOTHING)]
    ]
    return {"columns": answers}


def _ties(question: _Referring) -> dict[str, object]:
    table = question.table.rsplit(".", 1)[-1]
    return {
        "references": [
            {"column": each.column, "parent": each.parent, "tie": tie, "reason": reason}
            for each in question.references
            for tie, reason in [
                TIES.get(f"{table}.{each.column}", ("mention", "It only names it."))
            ]
        ],
        "guesses": [],
    }


def _answer(request: _Request) -> object:
    name = "" if request.response_format is None else request.response_format.json_schema.name
    content = request.messages[-1].content
    if name == "verdicts":
        return _verdicts(_Table.model_validate_json(content))
    if name == "example":
        return {"example": _example(content)}
    if name == "rewrites":
        script = _Script.model_validate_json(content)
        return {"columns": [column for column in script.columns if column in script.script]}
    with contextlib.suppress(ValidationError):
        return _ties(_Referring.model_validate_json(content))
    return {"reply": "The demo's judge plans nothing.", "steps": []}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._send({"data": [{"id": MODEL}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        request = _Request.model_validate_json(self.rfile.read(length))
        message = {"role": "assistant", "content": json.dumps(_answer(request))}
        self._send({"choices": [{"message": message}]})

    def _send(self, payload: object) -> None:
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        """Stay quiet: the generator prints its own progress."""


def serve() -> tuple[ThreadingHTTPServer, str]:
    """Start the judge on a free loopback port; its base URL ends in ``/v1``."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"
