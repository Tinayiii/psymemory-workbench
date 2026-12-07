(function (root, factory) {
  "use strict";
  const exported = factory();
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (root) root.TimelineView = exported;
})(typeof globalThis === "undefined" ? this : globalThis, function () {
  "use strict";

  function groupTimelineEvents(events, options) {
    const config = options || {};
    const groups = new Map();
    [...(events || [])]
      .sort((left, right) => config.eventTimeValue(left) - config.eventTimeValue(right))
      .forEach((event) => {
        const eventDate = config.eventHasConfirmedDate(event) ? new Date(event.occurred_at) : null;
        const validDate = Boolean(eventDate) && !Number.isNaN(eventDate.getTime());
        const key = validDate
          ? `${eventDate.getFullYear()}-${String(eventDate.getMonth() + 1).padStart(2, "0")}`
          : ["invalid", "future_pending"].includes(event.occurred_at_status)
            ? "date-pending"
            : "undated";
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(event);
      });
    return Array.from(groups, ([key, items]) => ({ key, items }));
  }

  return { groupTimelineEvents };
});
