"""Convert an instruction into one reviewable, preconditioned change."""

import json
import re
from dataclasses import asdict, dataclass
from .demo_case import demo_inputs
from .inp_patch import _format_time_seconds, _patch_one_line, _section_name, _time_seconds, sha256_bytes

CASE = "fictional-two-pipe"
FIELDS = {"duration_s": "DURATION", "report_step_s": "REPORT TIMESTEP"}
LABELS = {"duration": "duration_s", "report interval": "report_step_s",
          "模拟时长": "duration_s", "报告间隔": "report_step_s"}
UNITS = {"hour": 3600, "hours": 3600, "minute": 60, "minutes": 60,
         "小时": 3600, "分钟": 60}
LOCAL_PATTERN = re.compile(
    r"(?:set (duration|report interval) to (\d{1,3}) (hours?|minutes?)[.]?"
    r"|(?:将|把)?(模拟时长|报告间隔)(?:改为|设为)\s*(\d{1,3})\s*(小时|分钟)[。]?)",
    re.IGNORECASE | re.ASCII,
)


class PlanError(ValueError):
    pass


@dataclass(frozen=True)
class SetTime:
    field: str
    value: int
    expected_old: int
    op: str = "set_time"
    units: str = "s"


@dataclass(frozen=True)
class CaseFiles:
    inp: bytes
    msx: bytes


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def load_case():
    return CaseFiles(*demo_inputs())


def check_instruction(text):
    if not isinstance(text, str) or not 1 <= len(text) <= 500 or not text.isprintable() or not text.strip():
        raise PlanError("Provide one instruction of at most 500 printable characters.")
    return text.strip()


def local_candidate(text):
    match = LOCAL_PATTERN.fullmatch(text)
    if match is None:
        raise PlanError("Clarify one time change, for example 'Set duration to 6 hours'.")
    field, amount, unit = match.groups()[:3] if match[1] else match.groups()[3:]
    return {"field": LABELS[field.lower()], "value_s": int(amount) * UNITS[unit.lower()]}


def _time_rows(inp):
    lines = inp.splitlines(keepends=True)
    rows = {}
    section = None
    for index, line in enumerate(lines):
        heading = _section_name(line)
        if heading is not None:
            section = heading
            continue
        if section != "TIMES":
            continue
        text = line.decode("ascii").partition(";")[0].strip()
        for field, name in FIELDS.items():
            match = re.fullmatch(re.escape(name) + r"\s+(\S.*)", text, re.IGNORECASE)
            if match:
                seconds = _time_seconds(match[1])
                if field in rows or seconds is None:
                    raise PlanError(f"Ambiguous base time field: {name}.")
                rows[field] = (index, match[1], seconds)
    if rows.keys() != FIELDS.keys():
        raise PlanError("Missing public case time fields.")
    return lines, rows


def build_plan(case, text, candidate, planner, backend):
    if not isinstance(candidate, dict) or candidate.keys() != {"field", "value_s"}:
        raise PlanError("Specify exactly one allowed field and its target time in seconds.")
    field, value = candidate["field"], candidate["value_s"]
    if not isinstance(field, str) or field not in FIELDS or type(value) is not int:
        raise PlanError("The field must be duration_s or report_step_s, with integer seconds.")
    lines, rows = _time_rows(case.inp)
    index, old_text, old_value = rows[field]
    if value == old_value:
        raise PlanError("The requested time is already set in the bundled case.")
    times = {key: row[2] for key, row in rows.items()}
    times[field] = value
    duration, step = times["duration_s"], times["report_step_s"]
    if not (3600 <= duration <= 86400 and 300 <= step <= 3600 and step % 300 == 0 and duration % step == 0):
        raise PlanError("Use a duration of 1–24 h and a report interval of 5–60 min in 5 min increments. The interval must divide the duration.")
    new_text = _format_time_seconds(value)
    lines[index], _ = _patch_one_line(lines[index], FIELDS[field], old_text, new_text)
    patched = b"".join(lines)
    msx_digest = sha256_bytes(case.msx)
    return {
        "schema_version": 1,
        "case": CASE,
        "planner": planner,
        "instruction": text,
        "operation": asdict(SetTime(field, value, old_value)),
        "change": {"section": "TIMES", "key": FIELDS[field], "line": index + 1, "old": old_text, "new": new_text},
        "base_inputs_sha256": {"network.inp": sha256_bytes(case.inp), "reactions.msx": msx_digest},
        "run_inputs_sha256": {"network.inp": sha256_bytes(patched), "reactions.msx": msx_digest},
        "run_scope": {**times, "report_start_s": 0, "node": "J2", "species": ["A", "B"], "timeout_s": 60},
        "backend_sha256": backend,
    }, patched


def verify_plan(raw, approved_sha256, case, backend):
    if sha256_bytes(raw) != approved_sha256:
        raise PlanError("Approval digest does not match this proposal file.")
    try:
        saved = json.loads(raw)
        operation = saved["operation"]
        candidate = {"field": operation["field"], "value_s": operation["value"]}
        planner = saved["planner"]
        instruction = check_instruction(saved["instruction"])
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise PlanError("Invalid proposal file.") from exc
    if planner not in ("local", "deepseek"):
        raise PlanError("Unknown proposal source.")
    if planner == "local" and candidate != local_candidate(instruction):
        raise PlanError("Local proposal does not match the recorded instruction.")
    rebuilt, patched = build_plan(case, instruction, candidate, planner, backend)
    if raw != json_bytes(rebuilt):
        raise PlanError("Proposal scope, base inputs, or solver files changed. Create and review a new proposal.")
    return rebuilt, patched
