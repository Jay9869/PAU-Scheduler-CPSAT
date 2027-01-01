"""
Saving / reloading a timetable session, and editing an Excel timetable that was downloaded earlier.

- A "progress file" is one JSON holding everything needed to carry on later: the parsed input data,
  the current grids, manually scheduled cells and what the user chose to ignore.
- An SST/TYD Excel download can be uploaded again.  Only the class cells that changed are written
  back into the user's own file, so their formatting and extra notes survive.
"""
import base64
import gzip
import io
import json
import re
from datetime import datetime

from openpyxl import load_workbook

FORMAT = 'pau-timetable-session'
VERSION = 1

META_SHEET = '_restore'          # very hidden sheet: who teaches each class (not visible in the layout)
CHUNK = 30000                    # an Excel cell holds at most 32767 characters
SLOTS = 10
DAY_NAMES = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY']
FIRST_TIME_COL = 4               # columns: code, name, units, then TIME / DAY / CLASSROOM per day


class SessionError(ValueError):
    """A problem with an uploaded file, worded for the user."""


def parse_cell(cell):
    """'Course: X, Lecturer: Y, Room: Z' -> (course, lecturer, room); blanks for FREE / BREAK."""
    text = str(cell or '').strip()
    if not text or text.upper() in ('FREE', 'BREAK'):
        return '', '', ''

    def grab(label):
        m = re.search(label + r'\s*:\s*(.*?)(?=\s*,?\s*(?:Course|Lecturer|Room)\s*:|$)', text, re.I | re.S)
        return m.group(1).strip().rstrip(',').strip() if m else ''

    return grab('Course'), grab('Lecturer'), grab('Room')


def _group_name(entry):
    group = entry.get('student_group')
    return str(group.get('name') if isinstance(group, dict) else group or '').strip()


def check_timetables(timetables):
    if not isinstance(timetables, list) or not timetables:
        raise SessionError('The file contains no timetables.')
    for entry in timetables:
        rows = entry.get('timetable') if isinstance(entry, dict) else None
        if not _group_name(entry if isinstance(entry, dict) else {}) or not isinstance(rows, list) \
                or not all(isinstance(r, list) and len(r) == 6 for r in rows):
            raise SessionError('The timetables in this file are damaged or incomplete.')


# ---------------------------------------------------------------- progress file
def build_bundle(*, timetables, manual_cells, ui, json_data, filename, excel=None):
    check_timetables(timetables)
    return {
        'format': FORMAT,
        'version': VERSION,
        'saved_at': datetime.now().isoformat(timespec='seconds'),
        'source_file': filename,
        'input': json_data,
        'timetables': timetables,
        'manual_cells': [str(c) for c in (manual_cells or [])],
        'ui': ui if isinstance(ui, dict) else {},
        'excel': excel,
    }


def read_bundle(raw_bytes):
    try:
        bundle = json.loads(raw_bytes.decode('utf-8-sig'))
    except Exception:
        raise SessionError('This is not a readable JSON file.')
    if not isinstance(bundle, dict) or bundle.get('format') != FORMAT:
        raise SessionError('This is not a progress file saved with the "Save Progress" button.')
    if bundle.get('version') != VERSION:
        raise SessionError('This progress file was made by a different version of the system.')
    check_timetables(bundle.get('timetables'))
    return bundle


# ---------------------------------------------------------------- hidden data sheet
def _read_meta(wb):
    """The hidden sheet as {'classes': [...], 'input': {...} or None}; None if absent or unreadable."""
    if META_SHEET not in wb.sheetnames:
        return None
    try:
        packed = ''.join(str(row[0]) for row in wb[META_SHEET].iter_rows(values_only=True) if row[0])
        meta = json.loads(gzip.decompress(base64.b64decode(packed)))
        if isinstance(meta, list):              # first version: lecturers only
            meta = {'classes': meta, 'input': None}
        return meta
    except Exception:
        return None


def embed_data(wb, timetables, source=None):
    """Keep who teaches each class, and the input data used for violation checks, in a very hidden sheet."""
    classes = []
    for entry in timetables:
        group = _group_name(entry)
        for r, row in enumerate(entry.get('timetable') or []):
            for d, cell in enumerate(row[1:6]):
                course, lecturer, _ = parse_cell(cell)
                if course and lecturer and lecturer != 'Unknown':
                    classes.append([group, r, d, course, lecturer])
    if source is None:
        source = (_read_meta(wb) or {}).get('input')
    payload = json.dumps({'classes': classes, 'input': source}, default=str).encode('utf-8')
    packed = base64.b64encode(gzip.compress(payload)).decode('ascii')
    if META_SHEET in wb.sheetnames:
        del wb[META_SHEET]
    ws = wb.create_sheet(META_SHEET)
    for i in range(0, len(packed), CHUNK):
        ws.cell(row=i // CHUNK + 1, column=1, value=packed[i:i + CHUNK])
    ws.sheet_state = 'veryHidden'


def restrict_input(json_data, group_names):
    """Only the groups that are in the file, so classes of other groups are not reported as missing."""
    names = {str(n).strip() for n in group_names}
    groups = json_data.get('studentgroups') or json_data.get('student_groups') or []
    kept = [g for g in groups if str(g.get('name', '')).strip() in names or str(g.get('id', '')).strip() in names]
    found = {str(g.get(k, '')).strip() for g in kept for k in ('name', 'id')}
    absent = sorted(names - found)
    if absent:
        raise SessionError('This input spreadsheet does not include these groups from the timetable: '
                           + ', '.join(absent[:5]) + ('...' if len(absent) > 5 else '')
                           + '. Choose the spreadsheet this timetable was made from.')
    ids = {str(g.get('id', '')).strip() for g in kept}
    courses = []
    for course in json_data.get('courses') or []:
        mine = [g for g in course.get('student_groupsID') or [] if str(g).strip() in ids]
        if mine:
            courses.append({**course, 'student_groupsID': mine})
    return {**json_data, 'studentgroups': kept, 'student_groups': kept, 'courses': courses}


def set_group_ids(timetables, json_data):
    """Excel files only show group names; the checker matches on the input's group ID, which can differ."""
    ids = {str(g.get('name', '')).strip(): str(g.get('id', '')).strip() for g in json_data.get('studentgroups') or []}
    for entry in timetables:
        group = entry.get('student_group')
        if isinstance(group, dict) and ids.get(_group_name(entry)):
            group['id'] = ids[_group_name(entry)]


def fill_lecturers(timetables, json_data):
    """Give classes with no recorded lecturer the one the input spreadsheet assigns."""
    groups = json_data.get('studentgroups') or []
    names = {str(g.get('id')): str(g.get('name')) for g in groups}
    teacher = {}
    for course in json_data.get('courses') or []:
        who = course.get('facultyId') or (course.get('lecturers') or [None])[0]
        for gid in course.get('student_groupsID') or []:
            if who:
                teacher.setdefault((names.get(str(gid), str(gid)), course.get('code')), who)
    for entry in timetables:
        group = _group_name(entry)
        for row in entry['timetable']:
            for d in range(1, 6):
                course, lecturer, room = parse_cell(row[d])
                if course and lecturer in ('', 'Unknown') and (group, course) in teacher:
                    row[d] = f'Course: {course}, Lecturer: {teacher[(group, course)]}, Room: {room or "Unknown"}'
    return timetables


# ---------------------------------------------------------------- Excel
def _open(xlsx_bytes, **kwargs):
    try:
        return load_workbook(io.BytesIO(xlsx_bytes), **kwargs)
    except Exception:
        raise SessionError('This Excel file could not be opened. Upload the .xlsx file you downloaded.')


def _value(ws, row, col):
    """Cell text; a cell inside a merged block takes the block's value."""
    for merged in ws.merged_cells.ranges:
        if merged.min_row <= row <= merged.max_row and merged.min_col <= col <= merged.max_col:
            row, col = merged.min_row, merged.min_col
            break
    value = ws.cell(row=row, column=col).value
    return str(value).strip() if value is not None else ''


def _blocks(wb):
    """Yield (worksheet, header_row, group_name) for every student group table."""
    for ws in wb.worksheets:
        if ws.title == META_SHEET:
            continue
        for row in range(2, ws.max_row + 1):
            if all(str(ws.cell(row=row, column=FIRST_TIME_COL + 3 * d).value or '').strip().upper() == 'TIME'
                   and str(ws.cell(row=row, column=FIRST_TIME_COL + 3 * d + 1).value or '').strip().upper() == name
                   for d, name in enumerate(DAY_NAMES)):
                name = str(ws.cell(row=row - 1, column=1).value or '').strip()
                if name:
                    yield ws, row, name


def read_excel(xlsx_bytes, filename=''):
    """Turn a downloaded SST/TYD workbook back into grids. Returns (timetables, has_lecturers, input or None)."""
    wb = _open(xlsx_bytes, data_only=True)
    meta = _read_meta(wb)
    by_cell, by_course = {}, {}
    for group_, r_, d_, course_, lecturer_ in (meta or {}).get('classes', []):
        by_cell[(group_, r_, d_, course_)] = lecturer_
        by_course.setdefault((group_, course_), lecturer_)
    prefix = str(filename).upper()
    building = 'SST' if prefix.startswith('SST') else 'TYD' if prefix.startswith('TYD') else ''

    if 'Lecturer Timetables' in wb.sheetnames:
        raise SessionError('This is the lecturer timetable report. Only the "SST Timetables" and '
                           '"TYD Timetables" downloads can be updated.')
    timetables, seen = [], set()
    for ws, header, group in _blocks(wb):
        if group in seen:
            raise SessionError(f"The group '{group}' appears twice in this file. Keep one table per group.")
        seen.add(group)
        rows = []
        for r in range(SLOTS):
            row = [f'{8 + r:02d}:30']
            for d in range(5):
                course = _value(ws, header + 1 + r, FIRST_TIME_COL + 3 * d + 1)
                room = _value(ws, header + 1 + r, FIRST_TIME_COL + 3 * d + 2)
                if course.upper() == 'BREAK':
                    row.append('BREAK')
                elif not course:
                    row.append('')
                else:
                    lecturer = by_cell.get((group, r, d, course)) or by_course.get((group, course)) or 'Unknown'
                    row.append(f'Course: {course}, Lecturer: {lecturer}, Room: {room or "Unknown"}')
            rows.append(row)
        timetables.append({
            'student_group': {'name': group, 'id': group, 'building': building, 'effective_building': building},
            'timetable': rows,
        })
    if not timetables:
        raise SessionError('No student group tables were found. Only the "SST Timetables" and "TYD Timetables" '
                           'Excel downloads can be updated (not the lecturer or classroom reports).')
    return timetables, meta is not None, (meta or {}).get('input')


def write_excel(xlsx_bytes, timetables, source=None):
    """Write the edited grids back into the user's own workbook and return the new bytes."""
    wb = _open(xlsx_bytes)
    grids = {_group_name(t): t.get('timetable') or [] for t in timetables}

    def put(ws, row, col, text):
        if _value(ws, row, col) == text:
            return                                     # unchanged cells are left exactly as they were
        for merged in list(ws.merged_cells.ranges):
            if merged.min_row <= row <= merged.max_row and merged.min_col <= col <= merged.max_col:
                keep = ws.cell(merged.min_row, merged.min_col).value
                bounds = (merged.min_row, merged.max_row, merged.min_col, merged.max_col)
                ws.unmerge_cells(str(merged))
                for r in range(bounds[0], bounds[1] + 1):
                    for c in range(bounds[2], bounds[3] + 1):
                        ws.cell(r, c).value = keep
        ws.cell(row=row, column=col).value = text or None

    for ws, header, group in list(_blocks(wb)):
        grid = grids.get(group)
        if not grid:
            continue
        for r, grid_row in enumerate(grid[:SLOTS]):
            for d, cell in enumerate(grid_row[1:6]):
                course, _, room = parse_cell(cell)
                if str(cell).strip().upper() == 'BREAK':
                    course = 'BREAK'
                put(ws, header + 1 + r, FIRST_TIME_COL + 3 * d + 1, course)
                put(ws, header + 1 + r, FIRST_TIME_COL + 3 * d + 2, '' if room == 'Unknown' else room)

        # A class that was missing and has now been scheduled also goes into the course list on the left.
        placed = [parse_cell(cell)[0] for row in grid[:SLOTS] for cell in row[1:6]]
        key_rows = range(header + 1, header + 1 + SLOTS)
        listed = {_value(ws, row, 1) for row in key_rows}
        names = {x.get('code'): x.get('name') for x in (source or {}).get('courses', [])}
        for code in dict.fromkeys(p for p in placed if p and p not in listed):
            free = next((row for row in key_rows if not _value(ws, row, 1)), None)
            if free:
                ws.cell(free, 1).value, ws.cell(free, 2).value = code, names.get(code, '')
                ws.cell(free, 3).value = placed.count(code)
    embed_data(wb, timetables, source)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
