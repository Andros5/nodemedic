"""The JSON contract the LLM must answer in, and the validator that enforces it."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from nodemedic.common.models import RootCause


class Claim(BaseModel):
    claim: str = Field(min_length=3, max_length=400)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)


class RuledOut(BaseModel):
    label: RootCause
    reason: str = Field(max_length=300)
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)


class Diagnosis(BaseModel):
    root_cause_label: RootCause
    affected_node: str
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(min_length=5, max_length=600)
    causal_chain: list[Claim] = Field(min_length=1, max_length=6)
    ruled_out: list[RuledOut] = Field(default_factory=list, max_length=8)
    next_steps: list[str] = Field(default_factory=list, max_length=6)


def json_schema() -> dict[str, Any]:
    """A compact schema for response_format; llama.cpp and Ollama both accept it."""
    labels = [label.value for label in RootCause]
    ids = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "root_cause_label",
            "affected_node",
            "confidence",
            "summary",
            "causal_chain",
            "ruled_out",
            "next_steps",
        ],
        "properties": {
            "root_cause_label": {"type": "string", "enum": labels},
            "affected_node": {"type": "string"},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "summary": {"type": "string"},
            "causal_chain": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["claim", "evidence_ids"],
                    "properties": {"claim": {"type": "string"}, "evidence_ids": ids},
                },
            },
            "ruled_out": {
                "type": "array",
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["label", "reason", "evidence_ids"],
                    "properties": {
                        "label": {"type": "string", "enum": labels},
                        "reason": {"type": "string"},
                        "evidence_ids": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
            "next_steps": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
        },
    }


class ValidationResult(BaseModel):
    ok: bool
    diagnosis: Diagnosis | None = None
    errors: list[str] = Field(default_factory=list)
    cited_ids: list[str] = Field(default_factory=list)


def validate(
    raw: str | dict[str, Any], evidence_ids: set[str], nodes: set[str]
) -> ValidationResult:
    """Schema, known label, every claim cited, every cited ID real, a real node."""
    import json

    errors: list[str] = []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError as exc:
        return ValidationResult(ok=False, errors=[f"not JSON: {exc}"])
    try:
        diagnosis = Diagnosis.model_validate(data)
    except ValidationError as exc:
        return ValidationResult(
            ok=False, errors=[f"schema: {e['loc']}: {e['msg']}" for e in exc.errors()][:6]
        )
    cited = [i for c in diagnosis.causal_chain for i in c.evidence_ids]
    cited += [i for r in diagnosis.ruled_out for i in r.evidence_ids]
    unknown = sorted({i for i in cited if i not in evidence_ids})
    if unknown:
        errors.append(f"cited evidence that does not exist: {', '.join(unknown)}")
    if nodes and diagnosis.affected_node not in nodes:
        errors.append(f"affected_node {diagnosis.affected_node!r} is not a node in the cluster")
    return ValidationResult(
        ok=not errors, diagnosis=diagnosis, errors=errors, cited_ids=list(dict.fromkeys(cited))
    )
