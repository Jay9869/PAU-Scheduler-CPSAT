// Which student groups teach a given lecturer on a given day, and when.
//
// A timetable is an array of { student_group, timetable } where timetable[row][col]:
//   col 0 = time label of the row ("08:30"), cols 1..5 = Mon..Fri, cell = "Course: X, Lecturer: Y, Room: Z".
import { addOneHour } from './roomAvailability';

const DAY_INDEX = { MON: 0, TUE: 1, WED: 2, THU: 3, FRI: 4 };
const FULL_DAY = { MON: 'Monday', TUE: 'Tuesday', WED: 'Wednesday', THU: 'Thursday', FRI: 'Friday' };

export const fullDayName = (day) => FULL_DAY[String(day || '').trim().slice(0, 3).toUpperCase()] || String(day || '');

const lecturerOf = (cell) => {
  const m = /Lecturer:\s*([^,\n]+)/i.exec(String(cell || ''));
  return m ? m[1].trim() : '';
};
const courseOf = (cell) => {
  const m = /Course:\s*(.*?)(?=\s*,\s*Lecturer:|\s*,\s*Room:|$)/i.exec(String(cell || ''));
  return m ? m[1].trim() : '';
};
const roomOf = (cell) => {
  const m = /Room:\s*([^\n]+)$/i.exec(String(cell || ''));
  return m ? m[1].trim() : '';
};

/**
 * Every student group that has `lecturer` teaching on `day`, most hours first.
 * Each entry: { groupIdx, groupName, hours, firstCell: {row, col}, runs: [{ start, end, course, room, hours, row, col }] }
 * A "run" is one uninterrupted block of the same course (e.g. 14:30-17:30 PAU-CSC 112).
 */
export function collectLecturerGroups(timetables, lecturer, day) {
  const dayIdx = DAY_INDEX[String(day || '').trim().slice(0, 3).toUpperCase()];
  const wanted = String(lecturer || '').trim().toLowerCase();
  if (dayIdx === undefined || !wanted || !Array.isArray(timetables)) return [];

  const out = [];
  timetables.forEach((entry, groupIdx) => {
    const grid = entry && entry.timetable;
    if (!Array.isArray(grid)) return;
    const runs = [];
    let hours = 0;
    for (let r = 0; r < grid.length; r += 1) {
      const row = grid[r];
      const cell = Array.isArray(row) ? row[dayIdx + 1] : null;
      if (lecturerOf(cell).toLowerCase() !== wanted) continue;
      hours += 1;
      const course = courseOf(cell);
      const last = runs[runs.length - 1];
      if (last && last.course === course && last.lastRow === r - 1) {
        last.lastRow = r;
        last.hours += 1;
        last.end = addOneHour(String(row[0] || ''));
      } else {
        runs.push({ start: String(row[0] || ''), end: addOneHour(String(row[0] || '')), course, room: roomOf(cell),
                    hours: 1, row: r, col: dayIdx + 1, lastRow: r });
      }
    }
    if (hours > 0) {
      const sg = entry.student_group;
      out.push({
        groupIdx,
        groupName: (sg && (sg.name || sg.id)) || (typeof sg === 'string' ? sg : `Group ${groupIdx + 1}`),
        hours,
        firstCell: { row: runs[0].row, col: runs[0].col },
        runs,
      });
    }
  });
  return out.sort((a, b) => b.hours - a.hours || a.groupIdx - b.groupIdx);
}
