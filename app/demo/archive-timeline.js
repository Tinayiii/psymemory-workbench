/* Select one calendar date per original without changing the dates of its events. */
(() => {
  'use strict';
  const digits = '〇一二三四五六七八九';
  function normalize(value) {
    return String(value || '').normalize('NFKC').trim()
      .replace(/[〇零一二三四五六七八九十]+(?=\s*[年月日号])/g, number => {
        if (number.includes('十')) {
          const [tens, units] = number.split('十');
          return String((tens ? digits.indexOf(tens) : 1) * 10 + (units ? digits.indexOf(units) : 0));
        }
        return Array.from(number, digit => digit === '零' ? '0' : String(digits.indexOf(digit))).join('');
      });
  }
  function calendar(year, month, day) {
    if (+year < 1000 || +year > 9999) return null;
    if (month == null) return year;
    if (+month < 1 || +month > 12) return null;
    const yearMonth = year + '-' + String(month).padStart(2, '0');
    if (day == null) return yearMonth;
    const lastDay = new Date(Date.UTC(+year, +month, 0)).getUTCDate();
    return +day >= 1 && +day <= lastDay ? yearMonth + '-' + String(day).padStart(2, '0') : null;
  }
  const fullDates = [
    /^(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]/,
    /^(\d{4})(?:\s*[-./]\s*|\s+)(\d{1,2})(?:\s*[-./]\s*|\s+)(\d{1,2})/,
    /^(\d{4})(\d{2})(\d{2})/,
    /^(\d{1,2})(?:\s*[-./]\s*|\s+)(\d{1,2})(?:\s*[-./]\s*|\s+)(\d{4})/,
  ];
  function exactDay(value, heading) {
    for (const pattern of fullDates) {
      const match = pattern.exec(value);
      if (!match) continue;
      const suffix = value.slice(match[0].length);
      const clock = /^[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$/;
      const headingBoundary = /[日号]$/.test(match[0]) ||
        /^(?:[\s,，、:：；;。()[\]【】*]|星期|礼拜|周|天气|晴|阴|雨|雪|多云)/.test(suffix);
      if (suffix && !clock.test(suffix) && !(heading && headingBoundary)) return null;
      const [, a, b, c] = match;
      return a.length === 4 ? calendar(a, b, c) : calendar(c, b, a);
    }
    return null;
  }
  function headingDate(text) {
    // Markdown import can store its opening heading as the title, separately from the body.
    const firstLine = String(text || '').trimStart().split(/[\r\n]/, 1)[0].slice(0, 180);
    const line = normalize(firstLine).replace(/^[#>*\s【[(]+/, '')
      .replace(/^(?:日记|日期|写于|记录于)[\s:【[(]*/, '');
    return exactDay(line, true);
  }
  function occurrence(value) {
    const text = normalize(value);
    const day = exactDay(text, false);
    if (day) return day;
    const month = /^(\d{4})(?:\s*年\s*(\d{1,2})\s*月(?:份|初|末|上旬|中旬|下旬|左右|某天|的一天)?|[-./](\d{1,2}))$/.exec(text);
    if (month) return calendar(month[1], month[2] || month[3]);
    const year = /^(\d{4})(?:\s*年)?$/.exec(text);
    return year ? calendar(year[1]) : null;
  }
  function recordedDate(item) {
    return occurrence(item?.occurred_at_raw) || occurrence(item?.occurred_at);
  }
  function exportDay(item) {
    const name = String(item.raw_ref || '').split(/[\\/]/).pop();
    const file = /^(dsh-(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})\.\d{3}Z)\.txt#chunk-\d+$/i.exec(name);
    if (!file || file[1] !== item.title || +file[5] > 23 || +file[6] > 59 || +file[7] > 59) return null;
    return calendar(file[2], file[3], file[4]);
  }
  function completionDay(timestamp) {
    if (!timestamp || !/T.*(?:Z|[+-]\d{2}:?\d{2})$/i.test(timestamp)) return null;
    if (!exactDay(timestamp, false)) return null;
    const instant = new Date(timestamp);
    if (Number.isNaN(instant.getTime())) return null;
    return calendar(String(instant.getFullYear()), instant.getMonth() + 1, instant.getDate());
  }
  function originalDates(item, content) {
    const titleHeading = headingDate(item.title), bodyHeading = headingDate(content);
    const markdown = /\.(?:md|markdown)#chunk-\d+$/i.test(item.raw_ref || '');
    return {
      diary: markdown ? titleHeading || bodyHeading : bodyHeading || titleHeading,
      original: recordedDate(item) || exportDay(item),
    };
  }
  function sourceDates(item, content, byId, linkedIds, currentIds, changedIds) {
    const dates = originalDates(item, content);
    const head = item.source_extraction_head || item.extraction_head;
    const fingerprint = item.source_input_fingerprint || item.current_source_input_fingerprint;
    if (item.extraction_status === 'pending_reextract' ||
        (head?.source_input_fingerprint && fingerprint && head.source_input_fingerprint !== fingerprint)) return dates;
    const eventIds = head?.result_event_ids ?? linkedIds ?? [];
    const events = Array.from(eventIds).filter(id => !changedIds.has(id) && (!currentIds || currentIds.has(id)))
      .map(id => byId.get(id)).filter(event => event?.level === 'event');
    if (!Array.isArray(head?.result_event_ids) && events.length > 1) {
      const ordinal = event => Number(/::event-(\d+)$/.exec(event.raw.raw_ref || '')?.[1] ?? Infinity);
      events.sort((a, b) => ordinal(a) - ordinal(b) ||
        String(a.raw.created_at || '').localeCompare(String(b.raw.created_at || '')) || a.id.localeCompare(b.id));
    }
    // Keep the extraction's result order. One original is filed once, even if it recounts several dates.
    for (const event of events) {
      dates.event = recordedDate(event.raw);
      if (dates.event) break;
    }
    if (head && head.status !== 'legacy_baseline' && !head.legacy_baseline) {
      dates.extraction = completionDay(head.completed_at);
    } else {
      // A legacy baseline was written by a migration. Its system-extracted event can still date the actual write.
      const extracted = events.find(event => event.raw.origin === 'system_extracted' && completionDay(event.raw.created_at));
      if (extracted) dates.extraction = completionDay(extracted.raw.created_at);
    }
    return dates;
  }
  function conversationDates(chat, parts) {
    const first = field => parts.find(part => part?.[field])?.[field];
    return {
      diary: parts[0]?.diary || headingDate(chat.title),
      original: occurrence(chat.created_at) || first('original'),
      event: first('event'),
      extraction: first('extraction'),
    };
  }
  function display(dates) {
    const dateBasis = ['diary', 'original', 'event', 'extraction'].find(key => dates[key]) || null;
    return {date: dateBasis ? dates[dateBasis].replaceAll('-', '.') : '时间待确认', dateBasis};
  }
  window.dshArchiveTimeline = {originalDates, sourceDates, conversationDates, display};
})();
