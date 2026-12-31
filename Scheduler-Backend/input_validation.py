"""
Pre-scheduling validation of the Excel input template.

validate_input_workbook(path) returns a report:

    {
      "ok": bool,                       # False when at least one ERROR was found
      "errors":   [issue, ...],         # block the upload: scheduling would be impossible or meaningless
      "warnings": [issue, ...],         # upload continues, but the result may be wrong or surprising
      "info":     [issue, ...],         # facts worth knowing
      "summary":  {"errors": n, "warnings": n, "info": n},
    }

    issue = {"severity", "code", "sheet", "row", "message", "fix"}   # row is the Excel row number or None

Every check is wrapped so a bug in one check can never stop the others (or the upload).
The existing structural check (required sheets / columns) in transformer_api.py still runs first.
"""
from __future__ import annotations

import difflib
import re
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

# ---- timetable geometry (must match the scheduler) -------------------------------------------
DAYS = 5
HOURS_PER_DAY = 10
BREAK_SLOTS = 3                      # Mon/Wed/Fri 12:30
LATE_SLOTS_PER_WEEK = DAYS           # last hour of every day is not used
USABLE_SLOTS_PER_WEEK = DAYS * HOURS_PER_DAY - BREAK_SLOTS - LATE_SLOTS_PER_WEEK   # 42

DEFAULT_MAX_HOURS_PER_DAY = 4        # used by the scheduler when "Available Hours" is blank
VALID_BUILDINGS = {"TYD", "SST"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DAY_NAMES = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3, "fri": 4, "friday": 4,
}
ODD_CHARS = {
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",   # unicode hyphens/dashes
    "\u00a0": " ", "\u200b": "", "\u2007": " ", "\u202f": " ",                    # odd spaces / zero-width
}


# ---- small helpers ----------------------------------------------------------------------------
def _s(v: Any) -> str:
    """Cell -> stripped string ('' for blanks/NaN)."""
    if v is None:
        return ""
    try:
        if v != v:          # NaN
            return ""
    except Exception:
        pass
    return str(v).strip()


def _norm(v: Any) -> str:
    return re.sub(r"\s+", " ", _s(v)).lower()


def _int(v: Any) -> Optional[int]:
    t = _s(v)
    if not t:
        return None
    try:
        f = float(t)
    except Exception:
        return None
    return int(f) if f == int(f) else None


def _find_col(columns, *keys, startswith=False):
    cols = [(c, _norm(c)) for c in columns]
    for k in keys:                                   # exact first
        for c, n in cols:
            if n == k:
                return c
    for k in keys:
        for c, n in cols:
            if (n.startswith(k) if startswith else k in n):
                return c
    return None


def _clean_id(s: str) -> str:
    s = _s(s).lower()
    s = re.sub(r"^mailto:", "", s)
    return s.strip("() ")


def _split_lecturers(raw: str) -> List[str]:
    """Same splitting rule as the scheduler: only ',' and '/' separate lecturers."""
    raw = _s(raw)
    if not raw:
        return []
    return [p.strip() for p in re.split(r"\s*[,/]\s*", raw) if p.strip()]


def _hours_for(credits: int) -> int:
    return 3 if credits == 1 else credits     # scheduler rule: a 1-credit course gets 3 hours


def _group_building(raw_building: str) -> str:
    b = _s(raw_building).upper()
    if b.startswith("SST"):
        return "SST"
    if b.startswith("TYD"):
        return "TYD"
    return ""


class _Collector:
    def __init__(self):
        self.items: List[Dict[str, Any]] = []

    def add(self, severity, code, sheet, row, message, fix=None):
        self.items.append(dict(severity=severity, code=code, sheet=sheet, row=row,
                               message=message, fix=fix))


def _sample(rows, n=6):
    rows = list(rows)
    s = ", ".join(str(r) for r in rows[:n])
    return s + (f" (+{len(rows) - n} more)" if len(rows) > n else "")


# ---- main entry -------------------------------------------------------------------------------
def validate_input_workbook(file_or_path) -> Dict[str, Any]:
    import pandas as pd
    from transformer_api import _open_excel, _resolve_required_sheets

    xls = _open_excel(file_or_path)
    sheet_map = _resolve_required_sheets(xls.sheet_names)

    def read(name):
        df = pd.read_excel(xls, sheet_name=sheet_map[name], dtype=object)
        df = df.dropna(how="all")
        return df

    out = _Collector()
    try:
        L, R, G, C = read("Lecturers"), read("Classrooms"), read("Student Groups"), read("Courses")
    except Exception as e:
        out.add("error", "SHEET_READ", None, None, f"Could not read a sheet: {e}")
        return _finish(out)

    ctx: Dict[str, Any] = {}
    for fn in (_check_lecturers, _check_rooms, _check_groups, _check_courses, _check_feasibility):
        try:
            fn(out, ctx, L=L, R=R, G=G, C=C)
        except Exception as e:                          # never let one check kill the rest
            out.add("info", "CHECK_SKIPPED", None, None,
                    f"Internal check '{fn.__name__}' could not run ({type(e).__name__}: {e}).")
    return _finish(out)


TITLES = {
    "COURSE_MULTI_LECTURER": "Courses list more than one lecturer (only the first is scheduled)",
    "COURSE_LECT_FORMAT": "Lecturer cell has 'mailto:' or brackets (treated as a different person)",
    "COURSE_LECT_UNKNOWN": "Lecturer is not in the Lecturers sheet",
    "COURSE_CODE_CHARS": "Course code has hidden or look-alike characters",
    "COURSE_CODE_CREDIT_CLASH": "Same course code has different credit units in different groups",
    "COURSE_DUPLICATE": "Duplicate course rows for the same group",
    "COURSE_CREDITS": "Invalid credit units",
    "COURSE_NO_LECTURER": "Course has no lecturer",
    "COURSE_NO_GROUP": "Course has no student group",
    "COURSE_GROUP_UNKNOWN": "Course uses a student group that is not defined",
    "COURSE_ROOM_TYPE": "Course needs a room type that does not exist",
    "COURSE_CODE_TYPE_CLASH": "Same course code asks for different room types in different rows",
    "COURSE_NO_ROOM": "Group has no usable room of the course's room type",
    "COURSE_ROOM_TOO_SMALL": "Every usable room of the course's type is smaller than the group",
    "COURSE_ROOM_TYPE_CASE": "Room type spelled differently from the Classrooms sheet (matched automatically)",
    "COURSE_ONE_CREDIT": "One-credit courses are scheduled as 3 hours",
    "LECT_DUPLICATE": "Lecturer listed more than once",
    "LECT_BLANK_EMAIL": "Lecturer row has no email address",
    "LECT_EMAIL_FORMAT": "Lecturer email has 'mailto:' or extra spaces",
    "LECT_NOT_EMAIL": "Lecturer entry is not an email address",
    "LECT_ODD_DOMAIN": "Lecturer email has an unusual domain (possible typo)",
    "LECT_NO_STATUS": "Lecturer has no Status",
    "LECT_NEARLY_FULL": "Lecturer workload is nearly at its limit",
    "LECT_OVERLOADED": "Lecturer is assigned more hours than they can teach",
    "LECT_NO_COURSES": "Lecturer has no courses",
    "GROUP_SIZE": "Student group has no valid size",
    "GROUP_OVERLOADED": "Student group needs more hours than the week has",
    "GROUP_NEARLY_FULL": "Student group timetable is very tight",
    "GROUP_TOO_BIG": "Student group is larger than every room it may use",
    "GROUP_NO_COURSES": "Student group has no courses",
    "GROUP_DUPLICATE": "Duplicate student group ID",
    "GROUP_BUILDING": "Student group building is not TYD or SST",
    "ROOM_CAPACITY": "Room has no valid capacity",
    "ROOM_DUPLICATE": "Duplicate room name",
    "ROOMS_OVERLOADED": "Not enough room-hours for a room type",
    "ROOMS_NEARLY_FULL": "Room type is nearly fully booked",
    "TYD_ROOMS_OVERLOADED": "Not enough TYD room-hours for TYD groups",
}


def _finish(out: _Collector) -> Dict[str, Any]:
    order = {"error": 0, "warning": 1, "info": 2}
    items = sorted(out.items, key=lambda i: (order[i["severity"]], i["sheet"] or "", i["row"] or 0))
    errors = [i for i in items if i["severity"] == "error"]
    warnings = [i for i in items if i["severity"] == "warning"]
    info = [i for i in items if i["severity"] == "info"]
    grouped: Dict[str, Dict[str, Any]] = {}
    for i in items:
        if i["code"] == "SUMMARY":
            continue
        g = grouped.setdefault(i["code"], dict(code=i["code"], severity=i["severity"],
                                               title=TITLES.get(i["code"], i["code"]), count=0, items=[]))
        g["count"] += 1
        g["items"].append(i)
    return dict(ok=not errors, errors=errors, warnings=warnings, info=info,
                grouped=list(grouped.values()),
                summary=dict(errors=len(errors), warnings=len(warnings), info=len(info)))


# ---- Lecturers sheet --------------------------------------------------------------------------
def _check_lecturers(out, ctx, L, **_):
    ec = _find_col(L.columns, "lecturer email", "email")
    sc = _find_col(L.columns, "status")
    dc = _find_col(L.columns, "available days")
    tc = _find_col(L.columns, "available times")
    hc = _find_col(L.columns, "available hours")
    cc = _find_col(L.columns, "available consecutive hours", "consecutive")
    if ec is None:
        out.add("error", "LECT_NO_EMAIL_COL", "Lecturers", None,
                "The Lecturers sheet has no 'Lecturer Email' column.", "Add a 'Lecturer Email' column.")
        return

    lect: Dict[str, Dict[str, Any]] = {}
    seen_rows = defaultdict(list)
    domains = Counter()
    for idx, r in L.iterrows():
        row = idx + 2
        raw = _s(r[ec])
        raw_orig = str(r[ec]) if raw else ""
        if not raw:
            out.add("warning", "LECT_BLANK_EMAIL", "Lecturers", row,
                    "Row has data but no lecturer email, so it will be ignored.", "Fill in the email or delete the row.")
            continue
        key = raw.lower()
        seen_rows[key].append(row)
        if key.startswith("mailto:") or raw_orig != raw_orig.strip():
            out.add("warning", "LECT_EMAIL_FORMAT", "Lecturers", row,
                    f"Email '{raw}' has a 'mailto:' prefix or extra spaces around it. Courses that use the clean address will not match it.",
                    f"Use '{_clean_id(raw)}'.")
        if not EMAIL_RE.match(_clean_id(raw)):
            out.add("warning", "LECT_NOT_EMAIL", "Lecturers", row,
                    f"'{raw}' is not a valid email address (names are accepted, but they must be written identically everywhere).",
                    "Use the lecturer's email address.")
        else:
            domains[_clean_id(raw).split("@")[-1]] += 1
        lect[_clean_id(raw)] = dict(row=row, raw=raw)

        status = _s(r[sc]) if sc else ""
        if sc and not status:
            out.add("warning", "LECT_NO_STATUS", "Lecturers", row,
                    f"'{raw}': Status is blank (expected Full-Time or Adjunct).", "Fill in the Status column.")
        elif status and _norm(status) not in ("full-time", "full time", "adjunct", "part-time", "part time"):
            out.add("warning", "LECT_STATUS", "Lecturers", row,
                    f"'{raw}': unrecognised Status '{status}'.", "Use Full-Time or Adjunct.")

        if dc:
            for tok in [t for t in re.split(r"[ ,;]+", _s(r[dc])) if t]:
                if tok.lower() != "all" and tok.lower().rstrip(".") not in DAY_NAMES:
                    out.add("warning", "LECT_DAY", "Lecturers", row,
                            f"'{raw}': unrecognised day '{tok}' in Available Days.", "Use ALL or day names such as Mon, Tue.")
        if tc:
            for tok in [t for t in re.split(r"[ ,;]+", _s(r[tc])) if t]:
                if tok.lower() != "all" and not re.match(r"^\d{1,2}(:\d{2})?(-\d{1,2}(:\d{2})?)?$", tok):
                    out.add("warning", "LECT_TIME", "Lecturers", row,
                            f"'{raw}': Available Times value '{tok}' is not understood and will be ignored.",
                            "Use ALL or a range such as 9:00-14:00.")

        hours = cons = None
        for col, label in ((hc, "Available Hours"), (cc, "Available Consecutive Hours")):
            if col is None:
                continue
            v = _s(r[col])
            if not v:
                continue
            n = _int(v)
            if n is None:
                out.add("warning", "LECT_LIMIT_NUM", "Lecturers", row,
                        f"'{raw}': {label} '{v}' is not a whole number.", "Use a number from 2 to 8.")
            else:
                if not 2 <= n <= 8:
                    out.add("warning", "LECT_LIMIT_RANGE", "Lecturers", row,
                            f"'{raw}': {label} = {n} is outside 2-8 and will be changed to {max(2, min(8, n))}.",
                            "Use a number from 2 to 8.")
                if label == "Available Hours":
                    hours = max(2, min(8, n))
                else:
                    cons = max(2, min(8, n))
        if hours and cons and cons > hours:
            out.add("warning", "LECT_CONSEC_GT_HOURS", "Lecturers", row,
                    f"'{raw}': consecutive-hours limit ({cons}) is larger than daily hours ({hours}).",
                    "Consecutive hours should not exceed Available Hours.")

        lect[_clean_id(raw)].update(
            max_hours=hours or DEFAULT_MAX_HOURS_PER_DAY,
            days=_available_day_count(_s(r[dc]) if dc else ""))

    for key, rows in seen_rows.items():
        if len(rows) > 1:
            out.add("warning", "LECT_DUPLICATE", "Lecturers", rows[0],
                    f"Lecturer '{key}' appears {len(rows)} times (rows {_sample(rows)}). Only the last entry is used.",
                    "Keep one row per lecturer.")
    if domains:
        main, n_main = domains.most_common(1)[0]
        for key, d in lect.items():
            dom = key.split("@")[-1] if "@" in key else None
            if dom and dom != main and n_main >= 5:
                out.add("warning", "LECT_ODD_DOMAIN", "Lecturers", d["row"],
                        f"'{d['raw']}' has an unusual domain '{dom}' (most lecturers use '{main}'). Possible typo.",
                        "Check the spelling of the address.")
    ctx["lecturers"] = lect


def _available_day_count(raw: str) -> int:
    toks = [t.lower().rstrip(".") for t in re.split(r"[ ,;]+", raw) if t]
    if not toks or "all" in toks:
        return DAYS
    days = {DAY_NAMES[t] for t in toks if t in DAY_NAMES}
    return len(days) if days else DAYS


# ---- Classrooms sheet -------------------------------------------------------------------------
def _check_rooms(out, ctx, R, **_):
    nc = _find_col(R.columns, "room name", "name")
    bc = _find_col(R.columns, "building")
    pc = _find_col(R.columns, "capacity")
    tc = _find_col(R.columns, "classroom type", "room type", "type")
    rooms = []
    names = defaultdict(list)
    for idx, r in R.iterrows():
        row = idx + 2
        name = _s(r[nc]) if nc else ""
        if not name:
            out.add("warning", "ROOM_NO_NAME", "Classrooms", row, "Row has data but no room name; it is ignored.")
            continue
        names[_norm(name)].append(row)
        cap = _int(r[pc]) if pc else None
        if cap is None or cap <= 0:
            out.add("error", "ROOM_CAPACITY", "Classrooms", row,
                    f"Room '{name}' has a missing or invalid capacity ('{_s(r[pc]) if pc else ''}').",
                    "Enter the number of seats as a positive whole number.")
            cap = 0
        b = _group_building(_s(r[bc])) if bc else ""
        if bc and not b:
            out.add("warning", "ROOM_BUILDING", "Classrooms", row,
                    f"Room '{name}': building '{_s(r[bc])}' is not TYD or SST.", "Use TYD or SST.")
        rtype = _s(r[tc]) if tc else ""
        if tc and not rtype:
            out.add("warning", "ROOM_NO_TYPE", "Classrooms", row, f"Room '{name}' has no Classroom Type.",
                    "Fill in the type (e.g. Classroom, Comp Lab).")
        rooms.append(dict(name=name, cap=cap, building=b, type=_norm(rtype), type_raw=rtype, row=row))
    for k, rows in names.items():
        if len(rows) > 1:
            out.add("error", "ROOM_DUPLICATE", "Classrooms", rows[0],
                    f"Room name '{k}' is used {len(rows)} times (rows {_sample(rows)}); the scheduler cannot tell them apart.",
                    "Give every room a unique name.")
    if not rooms:
        out.add("error", "ROOM_NONE", "Classrooms", None, "The Classrooms sheet contains no rooms.")
    ctx["rooms"] = rooms


# ---- Student Groups sheet ---------------------------------------------------------------------
def _check_groups(out, ctx, G, **_):
    ic = _find_col(G.columns, "group id", "id")
    nc = _find_col(G.columns, "group name", "name")
    sc = _find_col(G.columns, "size")
    bc = _find_col(G.columns, "building")
    groups: Dict[str, Dict[str, Any]] = {}
    ids = defaultdict(list)
    for idx, r in G.iterrows():
        row = idx + 2
        gid = _s(r[ic]) if ic else ""
        gname = _s(r[nc]) if nc else ""
        if not gid and not gname:
            continue
        gid = gid or gname
        ids[gid].append(row)
        size = _int(r[sc]) if sc else None
        if size is None or size <= 0:
            out.add("error", "GROUP_SIZE", "Student Groups", row,
                    f"Group '{gid}' has a missing or invalid size ('{_s(r[sc]) if sc else ''}').",
                    "Enter the number of students as a positive whole number.")
            size = 0
        b = _group_building(_s(r[bc])) if bc else ""
        if not b:
            out.add("warning", "GROUP_BUILDING", "Student Groups", row,
                    f"Group '{gid}': building '{_s(r[bc]) if bc else ''}' is not TYD or SST, so the scheduler will guess it from the group name.",
                    "Use TYD or SST.")
        groups[gid] = dict(row=row, size=size, building=b, hours=0, courses=0)
    for gid, rows in ids.items():
        if len(rows) > 1:
            out.add("error", "GROUP_DUPLICATE", "Student Groups", rows[0],
                    f"Group ID '{gid}' appears {len(rows)} times (rows {_sample(rows)}).", "Group IDs must be unique.")
    if not groups:
        out.add("error", "GROUP_NONE", "Student Groups", None, "The Student Groups sheet contains no groups.")
    ctx["groups"] = groups


# ---- Courses sheet ----------------------------------------------------------------------------
def _check_courses(out, ctx, C, **_):
    groups, lect, rooms = ctx.get("groups", {}), ctx.get("lecturers", {}), ctx.get("rooms", [])
    cols = list(C.columns)
    code_c = _find_col(cols, "course code", "code")
    name_c = _find_col(cols, "course name")
    cred_c = _find_col(cols, "credit units", "credits", "credit")
    type_c = _find_col(cols, "classroom type", "room type")
    lec_c = _find_col(cols, "assigned lecturer emails", "assigned lecturers", "assigned lecturer", "lecturer")
    grp_cols = [c for c in cols if _norm(c).startswith("student group")]
    room_types = {r["type"] for r in rooms if r["type"]}
    group_by_lower = {_norm(g): g for g in groups}
    sheet_ids = list(lect.keys())

    rows_by_gc = defaultdict(list)          # (group, code) -> rows
    credits_by_code = defaultdict(lambda: defaultdict(list))
    types_by_code = defaultdict(lambda: defaultdict(list))
    lect_by_code = defaultdict(lambda: defaultdict(list))
    lect_hours = defaultdict(int)
    lect_with_courses = set()
    room_type_hours = defaultdict(int)
    tyd_hours = 0
    ctx["course_rows"] = []

    for idx, r in C.iterrows():
        row = idx + 2
        code_raw = _s(r[code_c]) if code_c else ""
        if not code_raw:
            out.add("warning", "COURSE_NO_CODE", "Courses", row, "Row has data but no Course Code; it is ignored.")
            continue
        code = _norm(code_raw)
        label = f"'{code_raw.strip()}'"

        odd = [c for c in code_raw if c in ODD_CHARS]
        if odd or code_raw != code_raw.strip():
            fixed = code_raw
            for k, v in ODD_CHARS.items():
                fixed = fixed.replace(k, v)
            out.add("warning", "COURSE_CODE_CHARS", "Courses", row,
                    f"Course code {code_raw!r} has hidden or look-alike characters (odd hyphen/space or trailing space). "
                    "The same course typed normally will not match it.", f"Retype it as '{fixed.strip()}'.")

        credits = _int(r[cred_c]) if cred_c else None
        if credits is None or not 1 <= credits <= 4:
            out.add("error", "COURSE_CREDITS", "Courses", row,
                    f"{label}: Credit Units '{_s(r[cred_c]) if cred_c else ''}' is missing or not a whole number from 1 to 4.",
                    "Enter 1, 2, 3 or 4.")
            credits = 0
        hours = _hours_for(credits)
        if credits == 1:
            ctx.setdefault("one_credit_rows", []).append(row)

        if type_c:
            rt = _norm(r[type_c])
            raw_type = _s(r[type_c])
            exact_types = {x["type_raw"] for x in rooms}
            if raw_type and raw_type not in exact_types and rt in room_types:
                spelled = next((x["type_raw"] for x in rooms if x["type"] == rt), raw_type)
                out.add("info", "COURSE_ROOM_TYPE_CASE", "Courses", row,
                        f"{label}: room type '{raw_type}' is spelled '{spelled}' in the Classrooms sheet; it is matched automatically.",
                        f"Use '{spelled}' to keep the sheets consistent.")
            if rt and room_types and rt not in room_types:
                out.add("error", "COURSE_ROOM_TYPE", "Courses", row,
                        f"{label}: needs room type '{_s(r[type_c])}' but no such room exists in Classrooms "
                        f"(available: {', '.join(sorted(room_types))}).", "Fix the type or add a room of that type.")
        else:
            rt = ""

        raw_lec = _s(r[lec_c]) if lec_c else ""
        lecs = _split_lecturers(raw_lec)
        if not lecs:
            out.add("error", "COURSE_NO_LECTURER", "Courses", row,
                    f"{label}: no lecturer assigned.", "Enter the lecturer's email.")
        else:
            if len(lecs) > 1:
                out.add("warning", "COURSE_MULTI_LECTURER", "Courses", row,
                        f"{label}: lists {len(lecs)} lecturers '{raw_lec}'. Only the first '{lecs[0]}' is scheduled; "
                        "the others are never checked for clashes or workload.",
                        "Assign one lecturer per course row (or one row per lecturer).")
            for l in lecs:
                lect_with_courses.add(_clean_id(l))
                cl = _clean_id(l)
                if l.lower().startswith("mailto:") or any(ch in l for ch in "()") or l != l.strip():
                    out.add("warning", "COURSE_LECT_FORMAT", "Courses", row,
                            f"{label}: lecturer '{l}' contains 'mailto:' or brackets, so it will NOT match '{cl}' in the Lecturers sheet "
                            "and will be treated as a different person.", f"Use '{cl}'.")
                elif sheet_ids and l.lower() not in sheet_ids:
                    near = difflib.get_close_matches(cl, sheet_ids, n=2, cutoff=0.75)
                    hint = f" Did you mean {' or '.join(near)}?" if near else ""
                    out.add("warning", "COURSE_LECT_UNKNOWN", "Courses", row,
                            f"{label}: lecturer '{l}' is not in the Lecturers sheet, so default limits are used and its "
                            f"clashes are tracked under that exact spelling only.{hint}",
                            "Add the lecturer to the Lecturers sheet or correct the spelling.")
            lect_by_code[code][_clean_id(lecs[0])].append(row)

        grps = [_s(r[c]) for c in grp_cols if _s(r[c])]
        if not grps:
            out.add("error", "COURSE_NO_GROUP", "Courses", row, f"{label}: no student group listed.",
                    "Fill in at least 'Student Group 1'.")
        seen_in_row = set()
        for g in grps:
            if g in seen_in_row:
                out.add("warning", "COURSE_GROUP_REPEAT", "Courses", row, f"{label}: group '{g}' is listed twice in the same row.")
                continue
            seen_in_row.add(g)
            if g not in groups:
                near = difflib.get_close_matches(g, list(groups), n=2, cutoff=0.7)
                case_fix = group_by_lower.get(_norm(g))
                hint = f" Did you mean '{case_fix}'?" if case_fix else (f" Did you mean {' or '.join(near)}?" if near else "")
                out.add("error", "COURSE_GROUP_UNKNOWN", "Courses", row,
                        f"{label}: student group '{g}' is not defined in the Student Groups sheet.{hint}",
                        "Use exactly the Group ID from the Student Groups sheet.")
                continue
            rows_by_gc[(g, code)].append(row)
            if rt and rooms:
                usable = [r for r in rooms if r["type"] == rt and not (groups[g]["building"] == "TYD" and r["building"] == "SST")]
                if not usable and rt in room_types:
                    out.add("error", "COURSE_NO_ROOM", "Courses", row,
                            f"{label}: group '{g}' needs room type '{_s(r[type_c])}' but every room of that type is in a building this group may not use.",
                            "Add a suitable room, or change the course's room type.")
                elif usable and groups[g]["size"] > max(r["cap"] for r in usable) > 0:
                    out.add("error", "COURSE_ROOM_TOO_SMALL", "Courses", row,
                            f"{label}: group '{g}' has {groups[g]['size']} students but the largest '{_s(r[type_c])}' room it may use seats "
                            f"{max(r['cap'] for r in usable)}.", "Add a bigger room or check the group size.")
            credits_by_code[code][credits].append((g, row))
            types_by_code[code][rt].append((g, row))
            groups[g]["hours"] += hours
            groups[g]["courses"] += 1
            if lecs:
                lect_hours[_clean_id(lecs[0])] += hours
            if rt:
                room_type_hours[rt] += hours
            if groups[g]["building"] == "TYD":
                tyd_hours += hours
            ctx["course_rows"].append(dict(group=g, code=code, hours=hours, lect=_clean_id(lecs[0]) if lecs else "", row=row))

    for (g, code), rws in rows_by_gc.items():
        if len(rws) > 1:
            out.add("warning", "COURSE_DUPLICATE", "Courses", rws[0],
                    f"Course '{code.upper()}' is listed {len(rws)} times for group '{g}' (rows {_sample(rws)}). "
                    "Its hours will be scheduled once per row.", "Delete the duplicate rows.")
    for code, by_cr in credits_by_code.items():
        if len(by_cr) > 1:
            detail = "; ".join(f"{cr} credits: {', '.join(sorted({g for g, _ in v}))}" for cr, v in sorted(by_cr.items()))
            first_row = min(rw for v in by_cr.values() for _, rw in v)
            out.add("warning", "COURSE_CODE_CREDIT_CLASH", "Courses", first_row,
                    f"Course code '{code.upper()}' has different credit units in different groups ({detail}). "
                    "The scheduler resolves a code to one course, so block rules (consecutive hours) can be applied wrongly.",
                    "Give the courses different codes (e.g. add a suffix).")
    for code, by_t in types_by_code.items():
        if len({t for t in by_t if t}) > 1:
            detail = "; ".join(f"'{t}': {', '.join(sorted({g for g, _ in v}))}" for t, v in sorted(by_t.items()))
            first_row = min(rw for v in by_t.values() for _, rw in v)
            out.add("warning", "COURSE_CODE_TYPE_CLASH", "Courses", first_row,
                    f"Course code '{code.upper()}' asks for different room types in different rows ({detail}). "
                    "The scheduler keeps one course per code, so one of these room types is ignored.",
                    "Give the courses different codes (e.g. add a suffix).")
    if ctx.get("one_credit_rows"):
        rows = ctx["one_credit_rows"]
        out.add("info", "COURSE_ONE_CREDIT", "Courses", rows[0],
                f"{len(rows)} one-credit course row(s) (rows {_sample(rows)}) will be scheduled as 3 hours per week each.")

    # lecturers listed in the sheet that teach nothing / groups with no courses
    for key, d in lect.items():
        if key not in lect_with_courses:
            out.add("info", "LECT_NO_COURSES", "Lecturers", d["row"], f"Lecturer '{d['raw']}' has no courses assigned.")
    for gid, g in groups.items():
        if g["courses"] == 0:
            out.add("warning", "GROUP_NO_COURSES", "Student Groups", g["row"],
                    f"Group '{gid}' has no courses in the Courses sheet.", "Add its courses or remove the group.")
    ctx.update(lect_hours=lect_hours, room_type_hours=room_type_hours, tyd_hours=tyd_hours)


# ---- cross-sheet feasibility ------------------------------------------------------------------
def _check_feasibility(out, ctx, **_):
    groups, lect, rooms = ctx.get("groups", {}), ctx.get("lecturers", {}), ctx.get("rooms", [])

    # a) a group can only sit in one place at a time
    for gid, g in groups.items():
        if g["hours"] > USABLE_SLOTS_PER_WEEK:
            out.add("error", "GROUP_OVERLOADED", "Student Groups", g["row"],
                    f"Group '{gid}' needs {g['hours']} class-hours per week but only {USABLE_SLOTS_PER_WEEK} usable slots exist "
                    f"(5 days x 10 hours - 3 breaks - 5 late slots).", "Remove or shorten some of its courses.")
        elif g["hours"] > 0.85 * USABLE_SLOTS_PER_WEEK:
            out.add("warning", "GROUP_NEARLY_FULL", "Student Groups", g["row"],
                    f"Group '{gid}' needs {g['hours']} of {USABLE_SLOTS_PER_WEEK} usable weekly slots; the timetable will be very tight.")

    # b) lecturer weekly capacity = daily limit x available days
    for key, hrs in ctx.get("lect_hours", {}).items():
        d = lect.get(key)
        if not d:
            max_day, days = DEFAULT_MAX_HOURS_PER_DAY, DAYS
        else:
            max_day, days = d.get("max_hours", DEFAULT_MAX_HOURS_PER_DAY), d.get("days", DAYS)
        cap = min(max_day * days, USABLE_SLOTS_PER_WEEK)
        label = d["raw"] if d else key
        row = d["row"] if d else None
        if hrs > cap:
            out.add("error", "LECT_OVERLOADED", "Lecturers" if d else "Courses", row,
                    f"Lecturer '{label}' is assigned {hrs} teaching hours per week but can teach at most {cap} "
                    f"({max_day} h/day x {days} day(s)).",
                    "Reassign some courses, or raise 'Available Hours' (max 8) / available days.")
        elif hrs > 0.85 * cap:
            out.add("warning", "LECT_NEARLY_FULL", "Lecturers" if d else "Courses", row,
                    f"Lecturer '{label}' is assigned {hrs} of a possible {cap} weekly hours; expect little flexibility.")

    # c) room capacity vs group size (TYD groups may not use SST rooms)
    for gid, g in groups.items():
        usable = [r for r in rooms if not (g["building"] == "TYD" and r["building"] == "SST")]
        best = max((r["cap"] for r in usable), default=0)
        if rooms and g["size"] > 0 and (not usable or g["size"] > best):
            out.add("error", "GROUP_TOO_BIG", "Student Groups", g["row"],
                    f"Group '{gid}' has {g['size']} students but the largest room it may use seats {best}.",
                    "Add a bigger room, or check the group size.")

    # d) total room-hours per room type, and TYD rooms for TYD groups
    for rt, hrs in ctx.get("room_type_hours", {}).items():
        n = sum(1 for r in rooms if r["type"] == rt)
        if n == 0:
            continue
        cap = n * USABLE_SLOTS_PER_WEEK
        if hrs > cap:
            out.add("error", "ROOMS_OVERLOADED", "Classrooms", None,
                    f"Courses need {hrs} room-hours of type '{rt}' per week but the {n} such room(s) offer only {cap}.",
                    "Add rooms of that type or reduce teaching hours.")
        elif hrs > 0.85 * cap:
            out.add("warning", "ROOMS_NEARLY_FULL", "Classrooms", None,
                    f"Rooms of type '{rt}' are {100 * hrs // cap}% booked ({hrs} of {cap} room-hours).")
    tyd_rooms = [r for r in rooms if r["building"] == "TYD"]
    if tyd_rooms and ctx.get("tyd_hours", 0) > len(tyd_rooms) * USABLE_SLOTS_PER_WEEK:
        out.add("error", "TYD_ROOMS_OVERLOADED", "Classrooms", None,
                f"TYD groups need {ctx['tyd_hours']} room-hours but only the {len(tyd_rooms)} TYD rooms may host them "
                f"({len(tyd_rooms) * USABLE_SLOTS_PER_WEEK} available).", "Add TYD rooms or move groups.")

    # e) summary facts
    out.add("info", "SUMMARY", None, None,
            f"{len(groups)} groups, {len(lect)} lecturers, {len(rooms)} rooms, "
            f"{sum(g['hours'] for g in groups.values())} class-hours per week to schedule.")


# ---- text rendering for API errors / logs -----------------------------------------------------
def format_report_text(report: Dict[str, Any], max_items: int = 10, include_warnings: bool = False) -> str:
    lines: List[str] = []

    def block(title, items):
        if not items:
            return
        lines.append(f"{title} ({len(items)}):")
        for i in items[:max_items]:
            where = f"[{i['sheet']}{' row ' + str(i['row']) if i['row'] else ''}] " if i["sheet"] else ""
            lines.append(f"  - {where}{i['message']}" + (f" -> {i['fix']}" if i.get("fix") else ""))
        if len(items) > max_items:
            lines.append(f"  ... and {len(items) - max_items} more")

    block("Errors that must be fixed", report["errors"])
    if include_warnings:
        block("Warnings", report["warnings"])
    return "\n".join(lines)