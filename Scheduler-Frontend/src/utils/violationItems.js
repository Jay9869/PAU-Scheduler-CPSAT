// Per-item ignoring inside a violation category (currently: SST 3-hour course not in one block).
export const ITEM_IGNORABLE_CATEGORY = 'Consecutive Slot Violations';
const SST_BLOCK_REASON = 'SST 3-hour course is not one 3-hour consecutive block';

export function isItemIgnorable(category, violation) {
  if (category !== ITEM_IGNORABLE_CATEGORY || !violation) return false;
  const reason = String(violation.reason || violation.issue || '');
  return reason.startsWith(SST_BLOCK_REASON);
}

// Stable key, so the choice survives reloads (group + course + days + times).
export function itemKey(category, violation) {
  const v = violation || {};
  const times = Array.isArray(v.times) ? v.times.join(',') : String(v.times || v.location || '');
  const days = Array.isArray(v.days) ? v.days.join(',') : String(v.days || v.day || '');
  return [category, v.group || '', v.course || '', days, times].join('|');
}

// Splits a category's items into those that still count and those the user ignored.
export function splitIgnoredItems(category, violations, ignoredKeys) {
  const set = new Set(ignoredKeys || []);
  const active = [];
  const ignored = [];
  (Array.isArray(violations) ? violations : []).forEach((violation, idx) => {
    if (isItemIgnorable(category, violation) && set.has(itemKey(category, violation))) {
      ignored.push({ violation, idx });
    } else {
      active.push({ violation, idx });
    }
  });
  return { active, ignored };
}
