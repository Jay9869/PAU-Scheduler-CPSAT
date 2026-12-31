#!/usr/bin/env python3
"""
Independent timetable verifier.

Uses ONLY the input Excel template and the generated timetable JSON
(fresh_timetable_data.json). It does not import any scheduler code, so a bug in
the scheduler's own constraint checker cannot hide a problem from it.

Usage:
    python verify_timetable.py INPUT.xlsx fresh_timetable_data.json [--report report.txt]
    python verify_timetable.py last_input_data.json fresh_timetable_data.json     (the scheduler's own parsed copy of the input)
"""
import argparse
import json
import re
import sys
from collections import defaultdict, Counter

import openpyxl

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"]
BREAK_ROW = 4                 # 12:30 row, Mon/Wed/Fri
BREAK_DAYS = {0, 2, 4}
CELL = re.compile(r"^Course:\s*(.*?),\s*Lecturer:\s*(.*?),\s*Room:\s*(.*)$")


def norm(s):
    return re.sub(r"\s+", " ", str(s or "")).strip().upper()


def hours_for(credits):
    # Program rule: a 1-credit course is scheduled for 3 hours; otherwise hours == credit units.
    return 3 if credits == 1 else credits


def load_input(path):
    wb = openpyxl.load_workbook(path, data_only=True)

    lecturers = {}
    for r in wb["Lecturers"].iter_rows(min_row=2, values_only=True):
        if not r[0]:
            continue
        email = str(r[0]).strip().lower()
        status = (r[3] or "").strip()
        try:
            maxh = int(r[6]) if r[6] not in (None, "") else 4
        except Exception:
            maxh = 4
        try:
            maxc = int(r[7]) if r[7] not in (None, "") else 3
        except Exception:
            maxc = 3
        lecturers[email] = dict(name=str(r[1] or "").strip().lower(), status=status, days=r[4], times=r[5],
                                max_hours=max(2, min(8, maxh)), max_consec=max(2, min(8, maxc)))

    rooms = {}
    for r in wb["Classrooms"].iter_rows(min_row=2, values_only=True):
        if r[0]:
            rooms[str(r[0]).strip()] = dict(building=r[1], capacity=int(r[2] or 0), type=r[3])

    groups = {}
    for r in wb["Student Groups"].iter_rows(min_row=2, values_only=True):
        if r[0]:
            groups[str(r[0]).strip()] = dict(name=r[1], size=int(r[4] or 0), building=r[5])

    expected = defaultdict(int)      # (group, code) -> hours
    course_info = {}                 # (group, code) -> dict
    dup_rows = Counter()
    for r in wb["Courses"].iter_rows(min_row=2, values_only=True):
        if not r[0]:
            continue
        code = norm(r[0])
        credits = int(r[3] or 0)
        raw = str(r[5] or "")
        parts = [p.strip().lower() for p in re.split(r"\s*[,/]\s*", raw.strip()) if p.strip()]
        lect = parts[0] if parts else ""          # the program only ever schedules the FIRST lecturer
        for g in r[6:10]:
            if g:
                key = (str(g).strip(), code)
                dup_rows[key] += 1
                expected[key] += hours_for(credits)
                course_info[key] = dict(name=r[1], credits=credits, room_type=r[4], lecturer=lect,
                                        all_lecturers=parts)
    return lecturers, rooms, groups, expected, course_info, dup_rows, wb


def load_input_json(path):
    """Same data as load_input(), but read from the scheduler's own parsed copy (last_input_data.json).
    This is exactly what the scheduler solved, so it is the right reference if the Excel file changed afterwards.
    (That file keeps only the first lecturer of each course, so co-lecturer checks need the Excel file.)"""
    d = json.load(open(path, encoding="utf-8"))
    lecturers = {}
    for f in d.get("faculties", []):
        email = str(f.get("id", "")).strip().lower()
        if not email:
            continue
        lecturers[email] = dict(name=str(f.get("name") or "").strip().lower(), status=f.get("status"), days=f.get("avail_days"), times=f.get("avail_times"),
                                max_hours=max(2, min(8, int(f.get("available_hours") or 4))),
                                max_consec=max(2, min(8, int(f.get("available_consecutive_hours") or 3))))
    rooms = {}
    for r in d.get("rooms", []):
        rooms[str(r.get("name") or r.get("Id")).strip()] = dict(building=r.get("building"),
                                                                capacity=int(r.get("capacity") or 0),
                                                                type=r.get("room_type"))
    credits_by_code = defaultdict(set)
    type_by_code = {}
    for c in d.get("courses", []):
        code = norm(c.get("code"))
        credits_by_code[code].add(int(c.get("credits") or 0))
        type_by_code[code] = c.get("required_room_type")
    groups, expected, course_info, dup_rows = {}, defaultdict(int), {}, Counter()
    for g in d.get("student_groups", []):
        gid = str(g.get("id")).strip()
        groups[gid] = dict(name=g.get("name"), size=int(g.get("no_students") or 0), building=g.get("building"))
        ids, teachers, hours = g.get("courseIDs", []), g.get("teacherIDS", []), g.get("hours_required", [])
        for i, cid in enumerate(ids):
            code = norm(cid)
            hrs = int(hours[i]) if i < len(hours) else 0
            cr = next(iter(credits_by_code[code])) if len(credits_by_code[code]) == 1 else hrs
            hrs = hours_for(cr) if cr else hrs     # the scheduler gives 1-credit courses 3 hours
            lect = str(teachers[i]).strip().lower() if i < len(teachers) else ""
            key = (gid, code)
            dup_rows[key] += 1
            expected[key] += hrs
            course_info[key] = dict(name=code, credits=cr, room_type=type_by_code.get(code), lecturer=lect,
                                    all_lecturers=[lect] if lect else [])
    return lecturers, rooms, groups, expected, course_info, dup_rows, None


def longest_run(hours):
    hs = sorted(set(hours))
    best = cur = 0
    prev = None
    for h in hs:
        cur = cur + 1 if prev is not None and h == prev + 1 else 1
        best = max(best, cur)
        prev = h
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx")
    ap.add_argument("json")
    ap.add_argument("--report")
    ap.add_argument("--alias", action="append", default=[],
                    help="what-if: treat two lecturer ids as the same person, e.g. pose1@pau.edu.ng=ose1@pau.edu.ng")
    a = ap.parse_args()

    if a.xlsx.lower().endswith('.json'):
        lecturers, rooms, groups, expected, course_info, dup_rows, wb = load_input_json(a.xlsx)
    else:
        lecturers, rooms, groups, expected, course_info, dup_rows, wb = load_input(a.xlsx)
    data = json.load(open(a.json, encoding="utf-8"))
    if isinstance(data, dict):
        # Accepts: timetable_data.json / /api/get-saved-timetable  -> {"timetables": [...]}
        #          /get-timetable-status/<id>                      -> {"result": {"timetables_raw": [...]}}
        inner = data.get("result") if isinstance(data.get("result"), dict) else data
        data = (inner.get("timetables_raw") or inner.get("timetables") or data.get("timetables")
                or data.get("timetables_raw") or data.get("data") or [])
    if not isinstance(data, list) or not data:
        sys.exit("Could not find a list of timetables in that file. Save the page from "
                 "/get-timetable-status/<id> or /api/get-saved-timetable/<id> as .json and try again.")

    problems = defaultdict(list)     # hard problems
    notes = defaultdict(list)        # informational / soft

    # ---- parse the timetable ------------------------------------------------
    events = []                      # dicts: group, day, hour, code, lect, room
    eff_building = {}
    seen_groups = set()
    for entry in data:
        gid = str(entry["student_group"]["id"]).strip()
        seen_groups.add(gid)
        eff_building[gid] = str(entry["student_group"].get("effective_building") or "").strip().upper()
        grid = entry["timetable"]
        if len(grid) != 10 or any(len(r) != 6 for r in grid):
            problems["Malformed grid"].append(f"{gid}: grid is not 10 rows x (time + 5 days)")
            continue
        for h, row in enumerate(grid):
            for d, cell in enumerate(row[1:]):
                if not cell or str(cell).strip().upper() == "FREE":
                    continue
                if cell == "BREAK":
                    if not (h == BREAK_ROW and d in BREAK_DAYS):
                        problems["Unexpected BREAK cell"].append(f"{gid} {DAYS[d]} row {h}")
                    continue
                m = CELL.match(cell)
                if not m:
                    problems["Unparseable cell"].append(f"{gid} {DAYS[d]} row {h}: {cell!r}")
                    continue
                events.append(dict(group=gid, day=d, hour=h, code=norm(m.group(1)),
                                   lect=m.group(2).strip().lower(), room=m.group(3).strip()))

    # The scheduler prints a lecturer's NAME in the timetable when the Lecturers sheet has one, and the email
    # otherwise.  Map names back to ids so limits and clashes are looked up for the right person.
    ids_by_name = defaultdict(set)
    for lid, L in lecturers.items():
        if L.get("name"):
            ids_by_name[L["name"]].add(lid)
    for e in events:
        if e["lect"] in lecturers:
            continue
        cands = ids_by_name.get(e["lect"])
        if cands:
            info = course_info.get((e["group"], e["code"]))
            exp_lect = info["lecturer"] if info else ""
            e["lect"] = exp_lect if exp_lect in cands else sorted(cands)[0]

    # ---- 1. groups present --------------------------------------------------
    for g in groups:
        if g not in seen_groups:
            problems["Group missing from timetable"].append(g)
    for g in seen_groups:
        if g not in groups:
            problems["Group in timetable but not in input"].append(g)

    # ---- 2. missing / extra classes ----------------------------------------
    got = Counter((e["group"], e["code"]) for e in events)
    for key, exp in expected.items():
        n = got.get(key, 0)
        if n != exp:
            problems["Missing or extra hours"].append(
                f"{key[0]} / {key[1]} ({course_info[key]['name']}): scheduled {n}h, expected {exp}h")
    for key, n in got.items():
        if key not in expected:
            problems["Class not in input for this group"].append(f"{key[0]} / {key[1]}: {n}h scheduled")
    for key, c in dup_rows.items():
        if c > 1:
            notes["Duplicate course rows in input"].append(f"{key[0]} / {key[1]} appears {c} times")

    # ---- 3. lecturer matches input, room exists, capacity, type ------------
    for e in events:
        info = course_info.get((e["group"], e["code"]))
        if info and e["lect"] != info["lecturer"]:
            problems["Wrong lecturer"].append(
                f"{e['group']} {e['code']} {DAYS[e['day']]} h{e['hour']}: {e['lect']} (input says {info['lecturer']})")
        r = rooms.get(e["room"])
        if r is None:
            problems["Unknown room"].append(f"{e['room']}")
            continue
        g = groups.get(e["group"])
        if g and r["capacity"] < g["size"]:
            problems["Room capacity too small"].append(
                f"{e['group']} ({g['size']}) in {e['room']} (cap {r['capacity']}) {DAYS[e['day']]} h{e['hour']}")
        if info and info["room_type"] and r["type"] and norm(info["room_type"]) != norm(r["type"]):
            problems["Wrong room type"].append(
                f"{e['group']} {e['code']} needs {info['room_type']}, got {r['type']} ({e['room']})")
        if g and r["building"]:
            gb = eff_building.get(e["group"]) or norm(g["building"])
            rb = norm(r["building"])
            if gb == "TYD" and rb == "SST":
                problems["TYD group placed in an SST room"].append(
                    f"{e['group']} in {e['room']} {DAYS[e['day']]} h{e['hour']}")
            elif gb == "SST" and rb == "TYD":
                notes["SST group placed in a TYD room (allowed, mildly discouraged)"].append(
                    f"{e['group']} in {e['room']}")

    # ---- 4. double booking: room, lecturer ---------------------------------
    by_room = defaultdict(list)
    by_lect = defaultdict(list)
    for e in events:
        by_room[(e["room"], e["day"], e["hour"])].append(e)
        by_lect[(e["lect"], e["day"], e["hour"])].append(e)
    for (room, d, h), es in by_room.items():
        if len(es) > 1:
            problems["Room double-booked"].append(
                f"{room} {DAYS[d]} h{h}: " + "; ".join(f"{x['group']} {x['code']}" for x in es))
    for (lect, d, h), es in by_lect.items():
        if len(es) > 1:
            problems["Lecturer double-booked"].append(
                f"{lect} {DAYS[d]} h{h}: " + "; ".join(f"{x['group']} {x['code']}" for x in es))

    # ---- 5. break / late ----------------------------------------------------
    for e in events:
        if e["hour"] == BREAK_ROW and e["day"] in BREAK_DAYS:
            problems["Class during break"].append(f"{e['group']} {e['code']} {DAYS[e['day']]}")
        if e["hour"] == 9:
            problems["Late class (17:30 slot)"].append(f"{e['group']} {e['code']} {DAYS[e['day']]}")

    # ---- 6. block shape per (group, course) --------------------------------
    by_gc = defaultdict(list)
    for e in events:
        by_gc[(e["group"], e["code"])].append(e)
    for (g, code), es in by_gc.items():
        info = course_info.get((g, code))
        if not info:
            continue
        cr = info["credits"]
        slots = sorted((e["day"], e["hour"]) for e in es)
        days_used = Counter(d for d, _ in slots)
        is_sst = (eff_building.get(g) or norm((groups.get(g) or {}).get("building"))) == "SST"
        if cr == 2:
            ok = len(slots) == 2 and slots[0][0] == slots[1][0] and slots[1][1] - slots[0][1] == 1
            if not ok:
                problems["2-credit course not one same-day 2h block"].append(f"{g} / {code}: {slots}")
        elif cr == 3 and len(slots) == 3:
            if is_sst:
                ok = len(days_used) == 1 and slots[1][1] - slots[0][1] == 1 and slots[2][1] - slots[1][1] == 1
                if not ok:
                    problems["SST 3-credit course not one 3h block"].append(f"{g} / {code}: {slots}")
            else:
                if max(days_used.values()) == 3:
                    # a preference, not a rule: a 2+1 split across days is preferred but one block is allowed
                    notes["Preference not met: TYD 3-credit course scheduled as one same-day block"].append(f"{g} / {code}: {slots}")
                has_pair = any(slots[i][0] == slots[i + 1][0] and slots[i + 1][1] - slots[i][1] == 1
                               for i in range(2))
                if not has_pair:
                    problems["TYD 3-credit course has no consecutive 2h block"].append(f"{g} / {code}: {slots}")
        elif cr in (1, 4):
            notes[f"{cr}-credit course layouts (no block rule enforced by the program)"].append(
                f"{g} / {code}: " + ", ".join(f"{DAYS[d]} h{h}" for d, h in slots))

    # ---- 7. same course, several rooms on one day ---------------------------
    for (g, code), es in by_gc.items():
        per_day = defaultdict(set)
        for e in es:
            per_day[e["day"]].add(e["room"])
        for d, rs in per_day.items():
            if len(rs) > 1:
                problems["Same course in several rooms on one day"].append(
                    f"{g} / {code} {DAYS[d]}: {sorted(rs)}")

    # ---- 8. lecturer workload ----------------------------------------------
    per_lect_day = defaultdict(lambda: defaultdict(set))
    for e in events:
        per_lect_day[e["lect"]][e["day"]].add(e["hour"])
    for lect, days in per_lect_day.items():
        L = lecturers.get(lect, dict(max_hours=4, max_consec=3))
        for d, hs in days.items():
            if len(hs) > L["max_hours"]:
                problems["Lecturer over daily hours"].append(
                    f"{lect} {DAYS[d]}: {len(hs)}h taught, limit {L['max_hours']}")
            run = longest_run(hs)
            if run > L["max_consec"]:
                problems["Lecturer over consecutive hours"].append(
                    f"{lect} {DAYS[d]}: {run}h in a row, limit {L['max_consec']}")

    # ---- 9. spread (soft) ---------------------------------------------------
    per_group_days = defaultdict(set)
    for e in events:
        per_group_days[e["group"]].add(e["day"])
    for g, ds in sorted(per_group_days.items()):
        if len(ds) < 5:
            tot = sum(1 for e in events if e["group"] == g)
            notes["Groups not using all 5 days (soft)"].append(f"{g}: {len(ds)}/5 days, {tot} class-hours")

    # ---- 10. things the program's own checker cannot see -------------------
    blind = defaultdict(list)
    sheet = set(lecturers)

    def clean(x):
        x = re.sub(r"^mailto:", "", x.strip().lower()).strip("() ")
        return x

    alias = {}
    for pair in a.alias:
        k, v = pair.lower().split("=")
        alias[clean(k)] = clean(v)

    def ident(x):
        x = clean(x)
        return alias.get(x, x)

    # a) courses whose input row lists more than one lecturer (program schedules only the first)
    for (g, code), info in course_info.items():
        if len(info["all_lecturers"]) > 1:
            blind["Course lists several lecturers; only the first is scheduled/checked"].append(
                f"{g} / {code}: {' | '.join(info['all_lecturers'])}")
    # b) lecturer ids that are not in the Lecturers sheet or only match after cleanup
    seen_u = set()
    for (g, code), info in course_info.items():
        for l in info["all_lecturers"]:
            if l in sheet:
                continue
            if (l, g, code) in seen_u:
                continue
            seen_u.add((l, g, code))
            c = clean(l)
            tag = f"cleans to '{c}' which IS in the sheet (same person split in two)" if c in sheet \
                else "not in Lecturers sheet at all"
            blind["Lecturer id not recognised"].append(f"{g} / {code}: '{l}' -> {tag}")
    # c) course code reused with different credit units across groups (program looks courses up by code only)
    by_code = defaultdict(set)
    for (g, code), info in course_info.items():
        by_code[code].add(info["credits"])
    for code, cr in by_code.items():
        if len(cr) > 1:
            blind["Same course code has different credit units in different groups"].append(
                f"{code}: credits {sorted(cr)} (the program resolves a code to ONE course)")
    # d) strict lecturer identity: clashes and workload using cleaned ids and ALL listed lecturers
    persons_of = {}
    for e in events:
        info = course_info.get((e["group"], e["code"]))
        names = info["all_lecturers"] if info else [e["lect"]]
        persons_of[id(e)] = {ident(n) for n in names if n}
    slot_people = defaultdict(list)
    for e in events:
        for p in persons_of[id(e)]:
            slot_people[(p, e["day"], e["hour"])].append(e)
    for (p, d, h), es in slot_people.items():
        if len(es) > 1:
            blind["Same person teaching two classes at once (strict identity)"].append(
                f"{p} {DAYS[d]} h{h}: " + "; ".join(f"{x['group']} {x['code']}" for x in es))
    pdh = defaultdict(lambda: defaultdict(set))
    for (p, d, h) in slot_people:
        pdh[p][d].add(h)
    for p, days in pdh.items():
        L = lecturers.get(p, dict(max_hours=4, max_consec=3))
        for d, hs in days.items():
            if len(hs) > L["max_hours"]:
                blind["Daily-hours limit exceeded (strict identity)"].append(
                    f"{p} {DAYS[d]}: {len(hs)}h, limit {L['max_hours']}")
            if longest_run(hs) > L["max_consec"]:
                blind["Consecutive-hours limit exceeded (strict identity)"].append(
                    f"{p} {DAYS[d]}: {longest_run(hs)}h in a row, limit {L['max_consec']}")

    # ---- report -------------------------------------------------------------
    out = []
    out.append(f"Input: {a.xlsx}\nTimetable: {a.json}")
    out.append(f"Groups: {len(seen_groups)}  |  scheduled class-hours: {len(events)}  |  "
               f"expected class-hours: {sum(expected.values())}")
    out.append("")
    total = sum(len(v) for v in problems.values())
    out.append(f"HARD PROBLEMS FOUND: {total}")
    if not problems:
        out.append("  none")
    for k, v in problems.items():
        out.append(f"  - {k}: {len(v)}")
        for line in v[:15]:
            out.append(f"      {line}")
        if len(v) > 15:
            out.append(f"      ... and {len(v) - 15} more")
    out.append("")
    out.append("NOTES / SOFT ITEMS (not counted above)")
    for k, v in notes.items():
        out.append(f"  - {k}: {len(v)}")
        for line in v[:12]:
            out.append(f"      {line}")
        if len(v) > 12:
            out.append(f"      ... and {len(v) - 12} more")
    out.append("")
    out.append("ISSUES THE PROGRAM'S OWN CHECKER CANNOT SEE")
    if a.alias:
        out.append("  (what-if aliases applied: " + ", ".join(a.alias) + ")")
    if not blind:
        out.append("  none")
    for k, v in blind.items():
        out.append(f"  - {k}: {len(v)}")
        for line in v[:20]:
            out.append(f"      {line}")
        if len(v) > 20:
            out.append(f"      ... and {len(v) - 20} more")
    text = "\n".join(out)
    print(text)
    if a.report:
        open(a.report, "w", encoding="utf-8").write(text)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()