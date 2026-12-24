// Room availability across several consecutive hours (used by the classroom picker).
//
// A timetable is an array of { student_group, timetable } where timetable[row][col]:
//   col 0        -> time label of the row (e.g. "08:30")
//   col 1..5     -> Mon..Fri, a cell such as "Course: X, Lecturer: Y, Room: Z", "FREE" or "BREAK"

export const MAX_BLOCK_HOURS = 3;

const ROOM_RE = /Room:\s*([^\n,]+)/;
const COURSE_RE = /Course:\s*(.*?)(?=\s*,?\s*(?:Lecturer:|Room:)|$)/i;

const norm = (v) => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();

export const roomOfCell = (cell) => {
  const m = String(cell || '').match(ROOM_RE);
  const room = m && m[1] ? m[1].trim() : '';
  return room && room !== 'Unknown' ? room : '';
};

export const courseOfCell = (cell) => {
  const m = String(cell || '').match(COURSE_RE);
  return m && m[1] ? m[1].trim() : '';
};

const groupLabel = (entry) =>
  (entry && entry.student_group && (entry.student_group.name || entry.student_group)) || 'Unknown Group';

// "09:30" -> "10:30"  (end time of a one-hour slot that starts at the label)
export const addOneHour = (label) => {
  const m = String(label || '').match(/^(\d{1,2}):(\d{2})/);
  if (!m) return '';
  const h = (parseInt(m[1], 10) + 1) % 24;
  return `${String(h).padStart(2, '0')}:${m[2]}`;
};

/**
 * For the clicked cell and the (maxHours - 1) cells after it, work out which rooms are taken.
 *
 * Returns an array (one entry per hour offset 0..maxHours-1):
 *   { label, blocked, usage }   usage = { roomName: groupName }
 *   blocked = true when that slot does not exist (end of day) or is a BREAK for this group.
 *
 * The class being edited never blocks itself: the current group's own cell at offset 0, and its cells
 * of the same course at later offsets, are ignored (they will be moved to the new room too).
 */
export function computeRoomUsageWindow({
  timetables,
  currentGroupIdx,
  currentRow,
  currentCol,
  courseName,
  maxHours = MAX_BLOCK_HOURS,
}) {
  const offsets = [];
  if (!Array.isArray(timetables) || currentRow === undefined || currentCol === undefined) return offsets;
  const own = timetables[currentGroupIdx];
  const wantedCourse = norm(courseName);

  for (let k = 0; k < maxHours; k += 1) {
    const row = currentRow + k;
    const ownRow = own && own.timetable && own.timetable[row];
    const label = ownRow ? String(ownRow[0] || '') : '';
    const ownCell = ownRow ? ownRow[currentCol] : undefined;
    const blocked = !ownRow || ownCell === undefined || String(ownCell).trim().toUpperCase() === 'BREAK';

    const usage = {};
    if (!blocked) {
      timetables.forEach((entry, idx) => {
        const cell = entry && entry.timetable && entry.timetable[row] ? entry.timetable[row][currentCol] : undefined;
        const room = roomOfCell(cell);
        if (!room) return;
        if (idx === currentGroupIdx && (k === 0 || (wantedCourse && norm(courseOfCell(cell)) === wantedCourse))) return;
        usage[room] = groupLabel(entry);
      });
    }
    offsets.push({ label, blocked, usage });
  }
  return offsets;
}

/**
 * Is `roomName` free for `hours` consecutive hours starting at the clicked cell?
 * Returns { free, reason } where reason (when not free) is
 *   { type: 'blocked', label }  or  { type: 'occupied', label, by, offset }.
 */
export function roomFreeForHours(roomName, offsets, hours) {
  const need = Math.max(1, Math.min(hours || 1, offsets.length || 1));
  for (let k = 0; k < need; k += 1) {
    const o = offsets[k];
    if (!o) return { free: true, reason: null };
    if (o.blocked) return { free: false, reason: { type: 'blocked', label: o.label, offset: k } };
    if (o.usage[roomName]) {
      return { free: false, reason: { type: 'occupied', label: o.label, by: o.usage[roomName], offset: k } };
    }
  }
  return { free: true, reason: null };
}

// "08:30-10:30" for a window of `hours` slots, or '' when unknown.
export function windowLabel(offsets, hours) {
  const n = Math.max(1, Math.min(hours || 1, offsets.length || 1));
  if (!offsets[0] || !offsets[0].label || !offsets[n - 1]) return '';
  return `${offsets[0].label}-${addOneHour(offsets[n - 1].label)}`;
}
