"""Contrats de données entre agents : chargement et validation des schémas."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .config import schemas_dir

SCHEMAS = ("development_request", "development_report", "architect_plan", "review", "final_report")


class ContractError(ValueError):
    def __init__(self, schema: str, errors: list[str]):
        super().__init__(f"{schema}: " + "; ".join(errors))
        self.schema = schema
        self.errors = errors


def schema_path(name: str) -> Path:
    if name not in SCHEMAS:
        raise KeyError(name)
    return schemas_dir() / f"{name}.schema.json"


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict[str, Any]:
    return json.loads(schema_path(name).read_text(encoding="utf-8"))


def cli_schema(name: str) -> dict[str, Any]:
    """Schéma remis aux CLI : sans les mots-clés que le mode strict refuse."""
    dropped = ("$schema", "$id", "title", "pattern", "minItems", "minLength")

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if k in dropped:
                    continue
                if k == "properties":
                    # Les clés de `properties` sont des noms de champs (dont « title ») : on les garde toutes.
                    out[k] = {name: clean(sub) for name, sub in v.items()}
                else:
                    out[k] = clean(v)
            return out
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node
    return clean(load_schema(name))


def validate(name: str, data: Any) -> dict[str, Any]:
    validator = Draft202012Validator(load_schema(name))
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        raise ContractError(name, [f"{'/'.join(map(str, e.path)) or '(racine)'}: {e.message}" for e in errors])
    return data


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def extract_json(text: str) -> Any | None:
    """Dernier objet JSON d'un texte libre (bloc ```json ou objet brut)."""
    if not text:
        return None
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    for block in reversed(_FENCE.findall(text)):
        try:
            return json.loads(block)
        except ValueError:
            continue
    start = text.rfind("{")
    while start >= 0:
        try:
            return json.loads(text[start:])
        except ValueError:
            start = text.rfind("{", 0, start)
    return None
