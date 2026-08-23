"""Finding schema + strict JSONL validation for finder output.

Pure parsing module: no file I/O, no environment access. Finders return
JSONL (one finding per line); this module turns that text into validated
`Finding` objects, downgrading uncertain claims and rejecting malformed
or nonsensical lines with an explanatory error instead of raising.
"""
from __future__ import annotations
import json
import re
from dataclasses import dataclass, field

SEVERITIES = ("blocker", "critical", "high", "medium", "low", "info")
# "confirmed"/"disproved" are reserved for the judge phase; a finder is
# never allowed to self-confirm, so that input value gets downgraded.
STATUSES = ("probable", "needs_verification")

_REQUIRED_FIELDS = (
    "status", "severity", "category", "title", "path", "start_line", "impact", "evidence",
)

_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9]*\s*\n(.*)\n\s*```\s*$", re.DOTALL)


@dataclass(frozen=True)
class Finding:
    id: str
    status: str
    severity: str
    confidence: float
    category: str
    title: str
    path: str
    start_line: int
    end_line: int
    impact: str
    trigger: str
    evidence: list[str] = field(default_factory=list)
    fix: str = ""
    dedupe_key: str = ""
    finder: str = ""


def _strip_code_fence(text: str) -> str:
    """Strip a single markdown code fence (```json ... ``` or ``` ... ```)
    wrapping the entire text, if present. Models love adding these."""
    match = _FENCE_RE.match(text)
    if match:
        return match.group(1)
    return text


def _parse_line(raw_line: str, finder_name: str, ordinal: int) -> Finding:
    """Parse and validate a single JSONL line. Raises ValueError on any
    problem (missing field, bad JSON, unknown severity)."""
    data = json.loads(raw_line)
    if not isinstance(data, dict):
        raise ValueError("finding line is not a JSON object")
    return _validate_finding(data, finder_name, ordinal)


def _validate_finding(data: dict, finder_name: str, ordinal: int) -> Finding:
    """Validate an already-parsed JSON object as a finding. Raises
    ValueError on any problem (missing field, unknown severity/status)."""
    missing = [name for name in _REQUIRED_FIELDS if name not in data]
    if missing:
        raise ValueError(f"missing required field(s): {', '.join(missing)}")

    severity = data["severity"]
    if severity not in SEVERITIES:
        raise ValueError(f"unknown severity: {severity!r}")

    status = data["status"]
    if status not in ("probable", "needs_verification", "confirmed"):
        raise ValueError(f"unknown status: {status!r}")
    if status == "confirmed":
        # Finders may not self-confirm findings; that's the judge's call.
        status = "probable"

    evidence = list(data["evidence"])
    trigger = data.get("trigger", "")
    if not evidence or not trigger:
        status = "needs_verification"

    path = data["path"]
    start_line = int(data["start_line"])
    category = data["category"]
    dedupe_key = data.get("dedupe_key") or f"{path}:{start_line}:{category}"
    finding_id = data.get("id") or f"{finder_name}-{ordinal:03d}"

    return Finding(
        id=finding_id,
        status=status,
        severity=severity,
        confidence=float(data.get("confidence", 0.0)),
        category=category,
        title=data["title"],
        path=path,
        start_line=start_line,
        end_line=int(data.get("end_line", start_line)),
        impact=data["impact"],
        trigger=trigger,
        evidence=evidence,
        fix=data.get("fix", ""),
        dedupe_key=dedupe_key,
        finder=finder_name,
    )


def _parse_whole_text_fallback(text: str, finder_name: str) -> tuple[list[Finding], list[str]] | None:
    """Fallback for models that ignore the JSONL contract and return one
    pretty-printed JSON object (or a JSON array of objects) instead. Returns
    (findings, errors) if the whole text parses as JSON and yields at least
    one valid finding; None if the whole text isn't valid JSON at all (in
    which case the caller keeps the original per-line errors)."""
    try:
        whole = json.loads(text)
    except json.JSONDecodeError:
        return None

    if isinstance(whole, dict):
        candidates = [whole]
    elif isinstance(whole, list):
        candidates = whole
    else:
        return None

    findings: list[Finding] = []
    errors: list[str] = []
    for i, obj in enumerate(candidates, start=1):
        if not isinstance(obj, dict):
            errors.append(f"whole-text item {i}: not a JSON object")
            continue
        try:
            findings.append(_validate_finding(obj, finder_name, len(findings) + 1))
        except (ValueError, TypeError, KeyError) as exc:
            errors.append(f"whole-text item {i}: {exc}")
    if not findings:
        return None
    return findings, errors


def parse_jsonl(text: str, finder_name: str) -> tuple[list[Finding], list[str]]:
    """Parse finder output (JSONL, optionally fenced) into validated
    Findings. Returns (valid findings, per-line error descriptions);
    empty input is a valid "no findings" response."""
    text = _strip_code_fence(text)
    findings: list[Finding] = []
    errors: list[str] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            findings.append(_parse_line(stripped, finder_name, len(findings) + 1))
        except (json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"line {line_no}: {exc}")

    if not findings and errors:
        # Real case (2026-08-18 live run): a model returned one
        # pretty-printed JSON object spanning many lines instead of JSONL,
        # which produced one parse error per line and lost the finding
        # entirely. Try the whole text as a single JSON value before
        # giving up.
        fallback = _parse_whole_text_fallback(text, finder_name)
        if fallback is not None:
            return fallback

    return findings, errors
