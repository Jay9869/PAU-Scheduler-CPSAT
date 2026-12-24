"""
Recompute constraint violations for a (possibly hand-edited) set of group timetables.

Why this exists
---------------
The constraint engine (constraints.py) works on a matrix  rooms x timeslots  where each cell holds ONE event.
A hand-edited timetable can legitimately contain two classes in the same room at the same time.  The old save
endpoint wrote the first class into the matrix and silently DROPPED the second one, so the engine then counted
the dropped class as a "missing class" and never reported the real problem (room already in use).

What this does instead
----------------------
* every class in the edited timetables is kept,
* classes that collide in a room are reported under "Different Student Group Overlaps" (room in use),
* the colliding class is parked in a free room at the SAME time slot purely so that all time-based checks
  (group/lecturer clashes, workload, consecutive hours, break, late, spread, missing/extra) stay correct,
* the room-based checks that parking would distort (room type/capacity/building, same course in several rooms)
  are re-evaluated against the room the user actually chose,
* cells that name an unknown room, or classes that are not part of the group's courses, are reported
  explicitly instead of being turned into a bogus "missing class".
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Optional

import numpy as np

from constraints import Constraints

DAYS_MAP = {0: "Mon", 1: "Tue", 2: "Wed", 3: "Thu", 4: "Fri"}


def _norm_key(value: Any) -> str:
    try:
        return " ".join(str(value or "").strip().split()).lower()
    except Exception:
        return ""


def parse_cell(cell_value: Any):
    """Return (course, room, lecturer) from a timetable cell, or (None, None, None) for empty cells."""
    if not cell_value:
        return None, None, None
    s = str(cell_value).strip()
    if not s or s.upper() in {"BREAK", "FREE"}:
        return None, None, None
    if "\n" in s:
        parts = [p.strip() for p in s.split("\n") if p.strip()]
        if not parts:
            return None, None, None
        c = next((p for p in parts if p.lower().startswith("course:")), None)
        l = next((p for p in parts if p.lower().startswith("lecturer:")), None)
        r = next((p for p in parts if p.lower().startswith("room:")), None)
        course = c.split(":", 1)[1].strip() if c else parts[0]
        lect = l.split(":", 1)[1].strip() if l else None
        room = r.split(":", 1)[1].strip() if r else (parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 else None))
        return course, room, lect
    m_c = re.search(r"\bCourse\s*:\s*(.*?)(?=\s*,\s*Lecturer\s*:|\s*,\s*Room\s*:|$)", s, flags=re.I)
    m_l = re.search(r"\bLecturer\s*:\s*(.*?)(?=\s*,\s*Course\s*:|\s*,\s*Room\s*:|$)", s, flags=re.I)
    m_r = re.search(r"\bRoom\s*:\s*(.*?)(?=\s*,\s*Course\s*:|\s*,\s*Lecturer\s*:|$)", s, flags=re.I)
    return (m_c.group(1).strip() if m_c else None,
            m_r.group(1).strip() if m_r else None,
            m_l.group(1).strip() if m_l else None)


def recompute_constraint_violations(input_data, timetables: List[Dict[str, Any]]) -> Dict[str, Any]:
    cons = Constraints(input_data)
    rooms = list(getattr(input_data, "rooms", []) or [])
    hours = int(getattr(input_data, "hours", 9) or 9)
    days = int(getattr(input_data, "days", 5) or 5)
    n_ts = hours * days

    room_index: Dict[str, int] = {}
    for idx, r in enumerate(rooms):
        for v in (getattr(r, "name", ""), getattr(r, "id", ""), getattr(r, "Id", "")):
            if str(v or "").strip():
                room_index[_norm_key(v)] = idx

    name_to_faculty = {}
    for fac in getattr(input_data, "faculties", []) or []:
        fid = str(getattr(fac, "faculty_id", "") or getattr(fac, "id", "") or "").strip()
        nm = str(getattr(fac, "name", "") or "").strip()
        if fid and nm and nm.lower() not in name_to_faculty:
            name_to_faculty[nm.lower()] = fid

    course_by_code, course_by_name = {}, {}
    for c in getattr(input_data, "courses", []) or []:
        code, name = str(getattr(c, "code", "") or "").strip(), str(getattr(c, "name", "") or "").strip()
        if code:
            course_by_code[_norm_key(code)] = code
        if name:
            course_by_name[_norm_key(name)] = code or name

    def resolve_course(raw: str) -> str:
        s = str(raw or "").strip()
        if ":" in s and s.lower().startswith("course"):
            s = s.split(":", 1)[1].strip()
        k = _norm_key(s)
        return course_by_code.get(k) or course_by_name.get(k) or s

    group_name_to_id = {}
    for g in getattr(input_data, "student_groups", []) or []:
        gn, gi = str(getattr(g, "name", "") or "").strip(), str(getattr(g, "id", "") or "").strip()
        if gn and gi:
            group_name_to_id[gn] = gi

    # pool[(group_id, course_code)] = event ids still available to be matched to a cell
    pool = defaultdict(list)
    pool_total = defaultdict(int)
    for eid, ev in (cons.events_map or {}).items():
        try:
            gid = str(getattr(ev.student_group, "id", "") or "").strip()
            cc = str(getattr(ev, "course_id", "") or "").strip()
            if gid and cc:
                pool[(gid, cc)].append(int(eid))
        except Exception:
            continue
    for k in pool:
        pool[k].sort()
        pool_total[k] = len(pool[k])

    # ---- 1. read every cell of every edited timetable -------------------------------------------
    placements: List[Dict[str, Any]] = []
    extras: List[Dict[str, Any]] = []             # cells with no matching class left in the group's course list
    for entry in timetables or []:
        sg = entry.get("student_group") or {}
        if isinstance(sg, dict):
            gid, gname = str(sg.get("id") or "").strip(), str(sg.get("name") or "").strip()
        else:
            gid, gname = str(getattr(sg, "id", "") or "").strip(), str(getattr(sg, "name", "") or sg or "").strip()
        if not gid and gname:
            gid = group_name_to_id.get(gname, "")
        if not gid:
            continue
        for h_idx, row in enumerate(entry.get("timetable") or []):
            if not isinstance(row, list) or len(row) < 2 or h_idx >= hours:
                continue
            for d_idx in range(min(days, max(0, len(row) - 1))):
                course_raw, room_raw, lect_raw = parse_cell(row[d_idx + 1])
                if not course_raw:
                    continue
                code = resolve_course(course_raw)
                ts = d_idx * hours + h_idx
                if not (0 <= ts < n_ts):
                    continue
                key = (gid, code)
                if not pool.get(key):
                    extras.append(dict(group_id=gid, group_name=gname, course=code, ts=ts, raw=course_raw,
                                       known=pool_total.get(key, 0) > 0))
                    continue
                eid = pool[key].pop(0)
                room_name = str(room_raw or "").strip()
                room_idx = room_index.get(_norm_key(room_name))
                lect = str(lect_raw or "").strip()
                if lect and lect.lower() != "unknown":
                    fid = lect if "@" in lect else name_to_faculty.get(lect.lower(), lect)
                    ev = cons.events_map.get(eid)
                    if ev is not None:
                        ev.faculty_id = fid
                placements.append(dict(eid=eid, gid=gid, ts=ts, room_idx=room_idx,
                                       room_name=room_name, ph=None))

    # ---- 2. build the matrix; park colliding / unknown-room classes in a free room at the same time --
    chromosome = np.empty((len(rooms), n_ts), dtype=object)
    chromosome[:] = None
    occupants = defaultdict(list)
    for p in placements:
        if p["room_idx"] is not None:
            occupants[(p["room_idx"], p["ts"])].append(p)

    parked: List[Dict[str, Any]] = []
    for (ri, ts), ps in occupants.items():
        chromosome[ri, ts] = ps[0]["eid"]
        parked.extend(ps[1:])
    parked.extend(p for p in placements if p["room_idx"] is None)

    def pick_free_room(p) -> Optional[int]:
        ev = cons.events_map.get(p["eid"])
        course = input_data.getCourse(ev.course_id) if ev else None
        grp = getattr(ev, "student_group", None)
        best, best_score = None, -1
        for i, r in enumerate(rooms):
            if chromosome[i, p["ts"]] is not None:
                continue
            score = 0
            if course is not None and getattr(r, "room_type", None) == getattr(course, "required_room_type", None):
                score += 4
            if grp is not None and getattr(grp, "no_students", 0) <= getattr(r, "capacity", 0):
                score += 2
            if grp is not None and getattr(grp, "is_sst", False) is False and str(getattr(r, "building", "")).upper().strip() == "SST":
                score -= 3
            if score > best_score:
                best, best_score = i, score
        return best

    unplaced: List[Dict[str, Any]] = []
    for p in parked:
        i = pick_free_room(p)
        if i is None:
            unplaced.append(p)
        else:
            chromosome[i, p["ts"]] = p["eid"]
            p["ph"] = i

    v = cons.get_detailed_constraint_violations(chromosome) or {}

    # ---- helpers for the corrections ---------------------------------------------------------------
    def ts_label(ts):
        t = cons.timeslots[ts]
        return DAYS_MAP.get(t.day), cons.format_hour(t.start_time + 8.5)

    def ev_info(eid):
        ev = cons.events_map.get(eid)
        course = input_data.getCourse(ev.course_id) if ev else None
        return ev, course

    # ---- 3. room already in use  ->  "Different Student Group Overlaps" -----------------------------
    room_in_use = []
    for (ri, ts), ps in sorted(occupants.items()):
        if len(ps) > 1:
            day, time = ts_label(ts)
            details = []
            for p in ps:
                ev, course = ev_info(p["eid"])
                if ev and course:
                    details.append(f"'{course.code}' (Group: '{ev.student_group.name}')")
            room_in_use.append({"room": rooms[ri].name, "day": day, "time": time, "events": details,
                                "location": f"{rooms[ri].name} on {day} at {time}"})
    v["Different Student Group Overlaps"] = list(v.get("Different Student Group Overlaps") or []) + room_in_use

    # ---- 4. room type / capacity / building  (judge the room the user chose, not the parking room) --
    park_keys = set()
    for p in parked:
        if p["ph"] is not None:
            ev, course = ev_info(p["eid"])
            day, time = ts_label(p["ts"])
            park_keys.add((rooms[p["ph"]].name, day, time, ev.student_group.name, course.code))
    rc = [e for e in (v.get("Room Capacity/Type Conflicts") or [])
          if (e.get("room"), e.get("day"), e.get("time"), e.get("group"), e.get("course")) not in park_keys]
    for p in parked:
        ev, course = ev_info(p["eid"])
        if not ev or not course:
            continue
        day, time = ts_label(p["ts"])
        grp = ev.student_group
        if p["room_idx"] is None:
            rc.append({"type": "Unknown Room", "room": p["room_name"] or "(blank)", "course": course.code,
                       "group": grp.name, "day": day, "time": time,
                       "location": f"'{p['room_name'] or '(blank)'}' is not a known room ({grp.name}, {course.code}) on {day} at {time}"})
            continue
        r = rooms[p["room_idx"]]
        base = {"room": r.name, "course": course.code, "group": grp.name, "day": day, "time": time,
                "location": f"{r.name} on {day} at {time}"}
        if r.room_type != course.required_room_type:
            rc.append({"type": "Room Type Mismatch", "room_type": r.room_type,
                       "required_type": course.required_room_type, **base})
        if grp.no_students > r.capacity:
            rc.append({"type": "Room Capacity Exceeded", "capacity": r.capacity, "students": grp.no_students, **base})
        if not grp.is_sst and str(getattr(r, "building", "") or "").upper().strip() == "SST":
            rc.append({"type": "Wrong Building (TYD in SST)", "building": r.building, **base})
    v["Room Capacity/Type Conflicts"] = rc

    # ---- 5. same course in several rooms on one day (use the chosen rooms) --------------------------
    affected = {(p["gid"], ev_info(p["eid"])[0].course_id) for p in parked if ev_info(p["eid"])[0] is not None}
    if affected:
        affected_codes = {(input_data.getCourse(c).code, g) for g, c in affected if input_data.getCourse(c)}
        gname_by_id = {str(getattr(g, "id", "")): getattr(g, "name", "") for g in cons.student_groups}
        affected_named = {(c, gname_by_id.get(g, "")) for c, g in affected_codes}
        sc = [e for e in (v.get("Same Course in Multiple Rooms on Same Day") or [])
              if (e.get("course"), e.get("group")) not in affected_named]
        rooms_by = defaultdict(set)
        for p in placements:
            ev, course = ev_info(p["eid"])
            if not ev or not course:
                continue
            if (course.code, ev.student_group.name) in affected_named:
                rooms_by[(course.code, ev.student_group.name, cons.timeslots[p["ts"]].day)].add(
                    rooms[p["room_idx"]].name if p["room_idx"] is not None else (p["room_name"] or "(unknown)"))
        for (code, gname, day), rs in rooms_by.items():
            if len(rs) > 1:
                d = DAYS_MAP.get(day, "Unknown")
                sc.append({"course": code, "group": gname, "day": d, "rooms": sorted(rs),
                           "location": f"{code} for {gname} on {d}"})
        v["Same Course in Multiple Rooms on Same Day"] = sc

    # ---- 6. missing / extra classes ----------------------------------------------------------------
    issues = list(v.get("Missing or Extra Classes") or [])
    missing_by_group = {k: list(val) for k, val in (v.get("missing_classes") or {}).items()}

    # classes that could not even be parked (every room busy at that time) are not really missing
    fixed = defaultdict(int)
    for p in unplaced:
        ev, course = ev_info(p["eid"])
        if ev and course:
            fixed[(ev.student_group.name, course.code)] += 1
    for (gname, code), n in fixed.items():
        for it in list(issues):
            if it.get("group") == gname and it.get("course") == code and it.get("issue") == "Missing":
                it["actual"] += n
                if it["actual"] >= it["expected"]:
                    issues.remove(it)
                lst = missing_by_group.get(gname, [])
                for _ in range(n):
                    j = next((i for i, m in enumerate(lst) if m.get("course") == code), None)
                    if j is not None:
                        lst.pop(j)
                if not lst:
                    missing_by_group.pop(gname, None)

    # cells holding a class that is not (or no longer) part of the group's course list
    by_gc = defaultdict(list)
    for x in extras:
        by_gc[(x["group_id"], x["course"])].append(x)
    for (gid, code), xs in by_gc.items():
        grp = next((g for g in cons.student_groups if str(getattr(g, "id", "")) == gid), None)
        gname = getattr(grp, "name", gid)
        total = pool_total.get((gid, code), 0)
        if total:
            issues.append({"group": gname, "course": code, "expected": total, "actual": total + len(xs),
                           "issue": "Extra", "location": f"{code} for {gname}"})
        else:
            for x in xs:
                day, time = ts_label(x["ts"])
                issues.append({"group": gname, "course": x["raw"], "expected": 0, "actual": 1, "issue": "Extra",
                               "location": f"'{x['raw']}' is not one of {gname}'s courses ({day} at {time})"})
    v["Missing or Extra Classes"] = issues
    v["missing_classes"] = missing_by_group
    return v
