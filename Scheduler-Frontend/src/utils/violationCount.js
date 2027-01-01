import { splitIgnoredItems } from './violationItems';

// Number shown on the "View Violations" button.
// = categories that have at least one violation, are listed in the violations dropdown,
//   and have not been ignored by the user (whole category, or every item in it).
export function countVisibleViolationCategories(details, listedCategories, ignoredCategories = [], ignoredItemKeys = []) {
  const d = details || {};
  const ignored = new Set(ignoredCategories || []);
  return Object.keys(d).filter((k) => {
    if (!listedCategories.has(k) || ignored.has(k) || !Array.isArray(d[k]) || d[k].length === 0) return false;
    return splitIgnoredItems(k, d[k], ignoredItemKeys).active.length > 0;
  }).length;
}