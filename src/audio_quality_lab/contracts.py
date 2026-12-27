"""Strict API input contracts; arbitrary analysis code/configuration is never accepted."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)

class AnalyzeRequest(Strict):
    asset_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile_id: str = Field(max_length=100)

class ReviewRequest(Strict):
    draft_revision: int | None = Field(default=None, ge=0)
    verdict: Literal["GO", "NO-GO", "UNCERTAIN"]
    notes: str = Field(default="", max_length=4000)
    analysis_exposed: bool = True
    listening_condition: Literal["original-level", "rms-attenuation-matched", "not-recorded"] = "original-level"
    start_seconds: float | None = Field(default=None, ge=0)
    end_seconds: float | None = Field(default=None, ge=0)
    supersedes: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

class DraftRequest(Strict):
    base_revision: int = Field(default=0, ge=0)
    notes: str = Field(default="", max_length=4000)
    verdict: Literal["GO", "NO-GO", "UNCERTAIN", ""] = ""

class CompareRequest(Strict):
    left: str = Field(pattern=r"^[0-9a-f]{32}$")
    right: str = Field(pattern=r"^[0-9a-f]{32}$")
    relationship: Literal["alternate-render", "unrelated-examples"] = "alternate-render"

class BlindReview(Strict):
    preference: Literal["A", "B", "NO-PREFERENCE", "BOTH-NO-GO", "UNCERTAIN"]
    notes: str = Field(default="", max_length=4000)
    listening_condition: Literal["original-level", "rms-attenuation-matched"] = "original-level"


class Result(Strict):
    """Versioned result envelope; nested measurements remain extensible dictionaries."""
    schema_id: Literal["nw.audio-lab.result/v1"] = Field(alias="schema")
    created_utc: str
    engine: dict
    asset: dict
    profile: dict
    execution: Literal["completed"]
    technical_eligibility: Literal["eligible-for-listening", "ineligible"]
    diagnostic_disposition: Literal["no-advisory-findings", "review-required", "ineligible"]
    human_acceptance: Literal["not-reviewed"]
    delivery_compliance: Literal["not-assessed"]
    metrics: dict
    checks: list[dict]
    findings: list[dict]
    silence_intervals: list[dict]
    analysis_conditions: dict
    plots: dict
    limitations: list[str]
    elapsed_seconds: float = Field(ge=0)
    reproducibility_key: str = Field(pattern=r"^[0-9a-f]{64}$")
    run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")

def validate_result(value: dict) -> None:
    """Reject a forged PASS envelope and internally inconsistent assessment identity."""
    import re
    from pydantic import ValidationError
    from .util import LabError, object_hash
    try:
        Result.model_validate(value)
        from .result_evidence import validate_evidence
        validate_evidence(value)
        asset = value["asset"]["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", asset):
            raise ValueError("Invalid audio identity")
        profile = dict(value["profile"])
        digest = profile.pop("sha256")
        if object_hash(profile) != digest:
            raise ValueError("Profile identity mismatch")
        expected = object_hash({"asset": asset, "profile": value["profile"],
                                "engine": value["engine"], "conditions": value["analysis_conditions"]})
        if expected != value["reproducibility_key"]:
            raise ValueError("Assessment identity mismatch")
        severities = {x["severity"] for x in value["findings"]}
        if not severities <= {"info", "warn", "fail"}:
            raise ValueError("Invalid finding severity")
        decision = "ineligible" if "fail" in severities else "review-required" if "warn" in severities else "no-advisory-findings"
        technical = "ineligible" if "fail" in severities else "eligible-for-listening"
        if value["diagnostic_disposition"] != decision or value["technical_eligibility"] != technical:
            raise ValueError("Assessment contradicts its findings")
        # canonical serialization rejects nested NaN/Infinity as well.
        object_hash(value)
    except (ValidationError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise LabError("RESULT_CONTRACT: missing or inconsistent assessment evidence.") from exc
