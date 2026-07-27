(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  root.TableFilterUtils = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const PERSIAN_DIGITS = '۰۱۲۳۴۵۶۷۸۹';
  const ARABIC_DIGITS = '٠١٢٣٤٥٦٧٨٩';
  const EMPTY_KEY = '__AI_ID_OCR_EMPTY__';

  function normalizeSearchText(value) {
    return String(value === null || value === undefined ? '' : value)
      .normalize('NFKC')
      .replace(/[يى]/g, 'ی')
      .replace(/ك/g, 'ک')
      .replace(/[ۀة]/g, 'ه')
      .replace(/[ؤ]/g, 'و')
      .replace(/[إأٱ]/g, 'ا')
      .replace(/[۰-۹]/g, digit => String(PERSIAN_DIGITS.indexOf(digit)))
      .replace(/[٠-٩]/g, digit => String(ARABIC_DIGITS.indexOf(digit)))
      .replace(/[\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim()
      .toLocaleLowerCase('fa');
  }

  function displayValue(value) {
    const text = String(value === null || value === undefined ? '' : value)
      .trim();
    return text || '(خالی)';
  }

  function filterKey(value) {
    const normalized = normalizeSearchText(value);
    return normalized ? `value:${normalized}` : EMPTY_KEY;
  }

  function rowMatches(item, columnFilters, globalQuery) {
    const cells = Array.isArray(item.cells) ? item.cells : [];
    for (const [index, allowed] of Object.entries(columnFilters || {})) {
      if (!(allowed instanceof Set)) continue;
      if (!allowed.has(filterKey(cells[Number(index)]))) return false;
    }
    const query = normalizeSearchText(globalQuery);
    if (!query) return true;
    return cells.some(cell => normalizeSearchText(cell).includes(query));
  }

  function filterRows(rows, columnFilters, globalQuery) {
    return (rows || []).filter(
      item => rowMatches(item, columnFilters, globalQuery)
    );
  }

  function uniqueValues(rows, column) {
    const values = new Map();
    (rows || []).forEach(item => {
      const value = item && Array.isArray(item.cells)
        ? item.cells[column] : '';
      const key = filterKey(value);
      if (!values.has(key)) {
        values.set(key, {
          key,
          label: displayValue(value),
          searchText: normalizeSearchText(value),
          count: 0,
        });
      }
      values.get(key).count += 1;
    });
    return [...values.values()].sort((left, right) =>
      left.label.localeCompare(right.label, 'fa', {numeric: true})
    );
  }

  return {
    EMPTY_KEY,
    displayValue,
    filterKey,
    filterRows,
    normalizeSearchText,
    rowMatches,
    uniqueValues,
  };
}));
