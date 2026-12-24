// Number shown on the "View Violations" button.
// = categories that have at least one violation, are listed in the violations dropdown,
//   and have not been ignored by the user.
export function countVisibleViolationCategories(details, listedCategories, ignoredCategories = []) {
  const d = details || {};
  const ignored = new Set(ignoredCategories || []);
  return Object.keys(d).filter(
    (k) => listedCategories.has(k) && !ignored.has(k) && Array.isArray(d[k]) && d[k].length > 0
  ).length;
}
