import React from 'react';
import { collectLecturerGroups, fullDayName } from '../utils/lecturerGroups';

// Opens from a "Lecturer Workload Violation": lists every student group that has this lecturer on that day,
// so the user can pick the one to open and fix.
const WorkloadGroupsModal = ({ violation, timetables, onPick, onClose }) => {
  if (!violation) return null;
  const groups = collectLecturerGroups(timetables, violation.lecturer, violation.day);
  const total = groups.reduce((n, g) => n + g.hours, 0);
  const limit = violation.max_allowed;
  const isConsecutive = /consecutive/i.test(String(violation.type || ''));

  const headline = isConsecutive
    ? `${violation.consecutive_hours} hours in a row (limit ${limit})`
    : `${violation.hours_scheduled} hours scheduled (limit ${limit})`;

  return (
    <>
      <div
        className="workload-groups-overlay"
        onClick={onClose}
        style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.45)', zIndex: 10040 }}
      />
      <div
        className="workload-groups-modal"
        role="dialog"
        aria-label="Student groups using this lecturer"
        style={{
          position: 'fixed', top: '50%', left: '50%', transform: 'translate(-50%, -50%)', zIndex: 10050,
          background: '#fff', borderRadius: '10px', width: 'min(560px, 92vw)', maxHeight: '80vh',
          display: 'flex', flexDirection: 'column', boxShadow: '0 10px 40px rgba(0,0,0,0.3)',
        }}
      >
        <div style={{ padding: '18px 22px', borderBottom: '1px solid #eee' }}>
          <div style={{ fontSize: '17px', fontWeight: 700, color: '#11214D' }}>{violation.lecturer}</div>
          <div style={{ marginTop: '4px', fontSize: '14px', color: '#555' }}>
            {fullDayName(violation.day)}: {headline}
          </div>
          <div style={{ marginTop: '6px', fontSize: '13px', color: '#666' }}>
            Pick a student group to open its timetable and move one of these classes.
          </div>
        </div>

        <div style={{ padding: '12px 22px', overflowY: 'auto' }}>
          {groups.length === 0 ? (
            <div style={{ color: '#6c757d', fontStyle: 'italic', padding: '12px 0' }}>
              No student group has this lecturer on {fullDayName(violation.day)} any more. The timetable may have changed
              since this violation was calculated.
            </div>
          ) : (
            groups.map((g) => (
              <button
                key={g.groupIdx}
                type="button"
                className="workload-group-option"
                onClick={() => onPick(g.groupIdx, g.firstCell.row, g.firstCell.col)}
                style={{
                  display: 'block', width: '100%', textAlign: 'left', background: '#f8f9fa', border: '1px solid #e0e0e0',
                  borderRadius: '8px', padding: '10px 14px', margin: '8px 0', cursor: 'pointer',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: '12px', fontWeight: 600, color: '#11214D' }}>
                  <span>{g.groupName}</span>
                  <span>{g.hours} hour{g.hours === 1 ? '' : 's'}</span>
                </div>
                {g.runs.map((run, i) => (
                  <div key={i} style={{ fontSize: '13px', color: '#444', marginTop: '3px' }}>
                    {run.start}–{run.end} &middot; {run.course}{run.room ? ` · ${run.room}` : ''}
                  </div>
                ))}
              </button>
            ))
          )}
          {groups.length > 0 && (
            <div style={{ fontSize: '12px', color: '#6c757d', marginTop: '6px' }}>
              {groups.length} group{groups.length === 1 ? '' : 's'}, {total} hour{total === 1 ? '' : 's'} in total.
            </div>
          )}
        </div>

        <div style={{ padding: '12px 22px', borderTop: '1px solid #eee', textAlign: 'right' }}>
          <button
            type="button"
            onClick={onClose}
            style={{ backgroundColor: '#11214D', color: 'white', padding: '8px 16px', border: 'none', borderRadius: '5px', cursor: 'pointer' }}
          >
            Back
          </button>
        </div>
      </div>
    </>
  );
};

export default WorkloadGroupsModal;
