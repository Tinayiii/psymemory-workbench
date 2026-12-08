/* Layout runs on selection and resize. Pan, zoom and motion reuse its anchors. */
(() => {
  'use strict';

  const turn = 2 * Math.PI;
  const randomFor = key => window.networkReferenceMotion.randomFor(key);
  const byId = (a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

  const goldenAngle = Math.PI * (3 - Math.sqrt(5));

  // Use the original star map's golden-angle spiral for the initial positions.
  // Keep space for each memory's evidence before placing its individual spokes.
  function scatter(items, box, round = false) {
    if (!items.length) return;
    items.sort((a, b) => b.extent - a.extent || a.order - b.order || byId(a, b));
    const area = items.reduce((sum, item) => sum + Math.PI * item.extent ** 2, 0);
    const availableArea = box.width * box.height * (round ? Math.PI / 4 : 1);
    const scale = Math.min(1, Math.sqrt(.48 * availableArea / area),
      .48 * Math.min(box.width, box.height) / items[0].extent);
    const phase = randomFor('spiral/' + items[0].id)() * turn;
    items.forEach((item, index) => {
      const random = randomFor('seed/' + item.id);
      const angle = phase + index * goldenAngle + (random() - .5) * .24;
      const fraction = items.length === 1 ? 0 : Math.sqrt((index + .42) / items.length);
      item.radius = item.extent * scale;
      item.center = {
        x: box.x + box.width / 2 + (box.width / 2 - item.radius) * fraction * Math.cos(angle),
        y: box.y + box.height / 2 + (box.height / 2 - item.radius) * fraction * Math.sin(angle),
      };
    });
    // Only touching disks move. This keeps the initial scatter instead of
    // spreading unrelated events onto rows or letting one hub fill a corner.
    for (let pass = 0; pass < 36; pass++) {
      let largestOverlap = 0;
      for (let i = 0; i < items.length; i++) {
        const a = items[i];
        for (let j = i + 1; j < items.length; j++) {
          const b = items[j], dx = b.center.x - a.center.x, dy = b.center.y - a.center.y;
          const separation = Math.hypot(dx, dy);
          const overlap = a.radius + b.radius - separation;
          if (overlap <= .25) continue;
          largestOverlap = Math.max(largestOverlap, overlap);
          const share = b.radius / (a.radius + b.radius);
          const x = overlap * (separation ? dx / separation : 1);
          const y = overlap * (separation ? dy / separation : 0);
          a.center.x -= x * share; a.center.y -= y * share;
          b.center.x += x * (1 - share); b.center.y += y * (1 - share);
        }
      }
      for (const item of items) {
        if (round) {
          const radius = box.width / 2;
          const dx = item.center.x - (box.x + radius), dy = item.center.y - (box.y + radius);
          const factor = Math.min(1, (radius - item.radius) / (Math.hypot(dx, dy) || 1));
          item.center.x = box.x + radius + dx * factor;
          item.center.y = box.y + radius + dy * factor;
        } else {
          item.center.x = Math.max(box.x + item.radius, Math.min(box.x + box.width - item.radius, item.center.x));
          item.center.y = Math.max(box.y + item.radius, Math.min(box.y + box.height - item.radius, item.center.y));
        }
      }
      if (largestOverlap < .5) break;
    }
  }

  function spokePoint(center, id, inner, outer, angle, step, index, tilt) {
    const random = randomFor('spoke/' + id);
    angle += (random() - .5) * .38 * step;
    // The 0.3.1 event detail alternates three distances around a mildly oval
    // outline. Vary each distance within its band so the tips do not trace a rim.
    const band = .06 + (index % 3) * .44 + (random() - .5) * .1;
    const oval = 1 - .12 * Math.sin(angle - tilt) ** 2;
    const length = (inner + (outer - inner) * band) * oval;
    return {x: center.x + length * Math.cos(angle), y: center.y + length * Math.sin(angle)};
  }

  function placeSpokes(items, center, radius, phase, occupiedAngles, points) {
    if (!items.length) return;
    let index = 0;
    function fill(start, step, count) {
      for (let i = 0; i < count; i++) {
        const {id} = items[index];
        points.set(id, spokePoint(center, id, radius * .59, radius, start + i * step, step, index, phase));
        index++;
      }
    }
    if (!occupiedAngles.length) {
      fill(phase, turn / items.length, items.length);
      return;
    }
    // Directions to shared events are fixed. Divide the remaining arcs among
    // the private events, always giving the next spoke to the widest gap.
    const angles = occupiedAngles.sort((a, b) => a - b);
    const gaps = angles.map((start, i) => ({start, arc: (angles[i + 1] ?? angles[0] + turn) - start, count: 0}));
    for (let i = 0; i < items.length; i++) {
      const widest = gaps.reduce((best, gap) => gap.arc / (gap.count + 1) > best.arc / (best.count + 1) ? gap : best);
      widest.count++;
    }
    for (const gap of gaps) {
      const step = gap.arc / (gap.count + 1);
      fill(gap.start + step, step, gap.count);
    }
  }

  function sharedPosition(event, points) {
    const {parents} = event;
    const box = parents[0].box;
    const average = get => parents.reduce((sum, parent) => sum + get(parent), 0) / parents.length;
    const middle = {x: average(parent => parent.center.x), y: average(parent => parent.center.y)};
    const radius = average(parent => parent.radius);
    const gap = Math.min(30, Math.max(18, radius * .55));
    const phase = randomFor('shared/' + event.id)() * turn;
    let best = middle, bestClearance = -1, bestCost = Infinity;
    // Look around the parents' centroid for a point with comparable edge
    // lengths which can still be selected separately from the previous nodes.
    for (let ring = 0; ring <= 4; ring++) {
      const count = ring ? 24 : 1;
      for (let i = 0; i < count; i++) {
        const angle = phase + turn * i / count, offset = radius * ring / 4;
        const p = {x: middle.x + offset * Math.cos(angle), y: middle.y + offset * Math.sin(angle)};
        if (p.x < box.x || p.y < box.y || p.x > box.x + box.width || p.y > box.y + box.height) continue;
        let clearance = gap * gap;
        for (const placed of points.values()) {
          clearance = Math.min(clearance, (p.x - placed.x) ** 2 + (p.y - placed.y) ** 2);
        }
        if (clearance < bestClearance) continue;
        const cost = average(parent => (distance(p, parent.center) - parent.radius) ** 2);
        if (clearance > bestClearance || cost < bestCost) {
          best = p;
          bestClearance = clearance;
          bestCost = cost;
        }
      }
    }
    return best;
  }

  // In a dense component, graph distance gives each shared event a place between
  // the memories it supports. A radial seed alone puts most such events in the middle.
  function arrangeSharedCluster(component, points) {
    const graph = new Map();
    for (const anchor of component.items) {
      const events = [...anchor.privateEvents, ...anchor.sharedEvents];
      graph.set(anchor.id, events.map(event => event.id));
      for (const event of events) {
        if (!graph.has(event.id)) graph.set(event.id, []);
        graph.get(event.id).push(anchor.id);
      }
    }
    const ids = [...graph.keys()];
    if (ids.length > 60) return; // Filtered group views can exceed the overview sampling budget.
    const paths = ids.map(id => {
      const hops = new Map([[id, 0]]), queue = [id];
      for (let i = 0; i < queue.length; i++) {
        for (const next of graph.get(queue[i])) {
          if (hops.has(next)) continue;
          hops.set(next, hops.get(queue[i]) + 1);
          queue.push(next);
        }
      }
      return ids.map(other => hops.get(other));
    });
    const {center, radius} = component;
    let layout = ids.map(id => {
      const point = points.get(id);
      return {x: (point.x - center.x) / radius, y: (point.y - center.y) / radius};
    });
    // Fit Euclidean distances to the hop counts. Run only on a layout change,
    // on the bounded overview sample. Hover and animation never move the anchors.
    for (let pass = 0; pass < 48; pass++) {
      layout = layout.map((p, i) => {
        let x = 0, y = 0, total = 0;
        layout.forEach((q, j) => {
          if (i === j) return;
          const hops = paths[i][j], weight = 1 / (hops * hops);
          const ratio = hops / (distance(p, q) || .001);
          x += weight * (q.x + (p.x - q.x) * ratio);
          y += weight * (q.y + (p.y - q.y) * ratio);
          total += weight;
        });
        return {x: x / total, y: y / total};
      });
    }
    const xs = layout.map(p => p.x), ys = layout.map(p => p.y);
    const left = Math.min(...xs), right = Math.max(...xs), top = Math.min(...ys), bottom = Math.max(...ys);
    const scale = 2 * radius / Math.max(right - left, bottom - top, .001);
    ids.forEach((id, i) => points.set(id, {
      x: center.x + (layout[i].x - (left + right) / 2) * scale,
      y: center.y + (layout[i].y - (top + bottom) / 2) * scale,
    }));
  }

  function spaceCompactNodes(points, width, height, fixedId) {
    if (points.size < 2) return;
    const inset = Math.min(16, width / 4, height / 4);
    const area = (width - 2 * inset) * (height - 2 * inset);
    const gapLimit = Math.min(fixedId ? 37 : 46, Math.sqrt(area / points.size) * .7);
    const baseGap = Math.min(fixedId ? 29 : 36, gapLimit);
    const centers = [...points.values()];
    const items = [...points].map(([id, point]) => ({
      point,
      fixed: id === fixedId,
      pressure: Math.min(1, centers.filter(other => other !== point && distance(point, other) < 44).length / 4),
    }));
    // Let crowded pockets borrow space from the surrounding canvas while keeping the selected anchor fixed.
    for (let pass = 0; pass < 36; pass++) {
      let adjusted = false;
      for (let i = 0; i < items.length; i++) {
        const a = items[i];
        for (let j = i + 1; j < items.length; j++) {
          const b = items[j];
          const gap = baseGap + (gapLimit - baseGap) * Math.max(a.pressure, b.pressure);
          const dx = b.point.x - a.point.x, dy = b.point.y - a.point.y;
          const separation = Math.hypot(dx, dy);
          const push = gap - separation;
          if (push <= .25) continue;
          const x = push * (separation ? dx / separation : 1);
          const y = push * (separation ? dy / separation : 0);
          const shareA = a.fixed ? 0 : b.fixed ? 1 : .5;
          a.point.x -= x * shareA; a.point.y -= y * shareA;
          b.point.x += x * (1 - shareA); b.point.y += y * (1 - shareA);
          adjusted = true;
        }
      }
      if (!adjusted) break;
      for (const {point} of items) {
        point.x = Math.min(width - inset, Math.max(inset, point.x));
        point.y = Math.min(height - inset, Math.max(inset, point.y));
      }
    }
  }

  function overview(nodes, width, height, evidenceByEvent, compact = false) {
    const points = new Map(), anchors = new Map(), shared = [];
    const ordered = [...nodes].sort(byId);
    function addAnchor(node) {
      anchors.set(node.id, {id: node.id, node, privateEvents: [], sharedEvents: [], angles: []});
    }
    for (const node of ordered) if (node.graphTier !== 2) addAnchor(node);
    for (const node of ordered) {
      if (node.graphTier !== 2) continue;
      const parents = (evidenceByEvent.get(node.id) || []).map(id => anchors.get(id)).filter(Boolean).sort(byId);
      if (!parents.length) addAnchor(node);
      else if (parents.length === 1) parents[0].privateEvents.push(node);
      else {
        const event = {id: node.id, parents};
        shared.push(event);
        for (const parent of parents) parent.sharedEvents.push(event);
      }
    }

    // Memories sharing an event form a local cluster. Other events and memories
    // each occupy a single position on the same spiral.
    const visited = new Set(), components = [];
    for (const anchor of anchors.values()) {
      if (visited.has(anchor)) continue;
      const component = {id: anchor.id, items: [], order: randomFor('cluster/' + anchor.id)()};
      const pending = [anchor];
      while (pending.length) {
        const current = pending.pop();
        if (visited.has(current)) continue;
        visited.add(current);
        const degree = current.privateEvents.length + current.sharedEvents.length;
        current.preferredRadius = degree ? 70 + degree * 4 : 0;
        current.extent = current.preferredRadius ? current.preferredRadius + 12 : current.node.graphTier === 1 ? 32 : 20;
        current.order = randomFor('hub/' + current.id)();
        component.items.push(current);
        for (const event of current.sharedEvents) for (const parent of event.parents) if (!visited.has(parent)) pending.push(parent);
      }
      component.extent = component.items.length === 1 ? anchor.extent
        : Math.sqrt(component.items.reduce((sum, item) => sum + item.extent ** 2, 0)) * 1.4;
      components.push(component);
    }
    const margin = Math.min(12, width / 6, height / 6);
    // Pack the clusters in an aspect-corrected space, then unfold them into
    // the canvas. A large connected component can use a wide window's side space.
    const stretch = compact ? Math.max(.8, Math.min(1.7, Math.sqrt(width / height))) : 1;
    const frame = {x: margin / stretch, y: margin, width: (width - 2 * margin) / stretch, height: height - 2 * margin};
    scatter(components, frame);
    for (const component of components) {
      let box = frame;
      if (component.items.length > 1) {
        const half = component.radius;
        box = {x: component.center.x - half, y: component.center.y - half, width: 2 * half, height: 2 * half};
        scatter(component.items, box, true);
      } else {
        const [anchor] = component.items;
        anchor.center = component.center;
        anchor.radius = component.radius;
      }
      for (const anchor of component.items) {
        anchor.radius *= anchor.preferredRadius / anchor.extent;
        anchor.box = box;
        points.set(anchor.id, anchor.center);
      }
    }
    for (const event of shared) {
      const point = sharedPosition(event, points);
      points.set(event.id, point);
      for (const parent of event.parents) parent.angles.push(Math.atan2(point.y - parent.center.y, point.x - parent.center.x));
    }
    for (const anchor of anchors.values()) {
      placeSpokes(anchor.privateEvents, anchor.center, anchor.radius, randomFor('phase/' + anchor.id)() * turn, anchor.angles, points);
    }
    // A bridge can pass through a third star's cell. With every spoke in
    // place, move a shared endpoint if it would obscure another hit target.
    for (const event of shared) {
      const old = points.get(event.id);
      if (![...points].some(([id, other]) => id !== event.id && distance(old, other) < 22)) continue;
      points.delete(event.id);
      points.set(event.id, sharedPosition(event, points));
    }
    if (compact) {
      for (const component of components) {
        if (component.items.length >= 4) arrangeSharedCluster(component, points);
      }
      for (const point of points.values()) point.x *= stretch;
      spaceCompactNodes(points, width, height);
    }
    return points;
  }

  function focus(nodes, id, width, height, compact = false) {
    const center = {x: width / 2, y: height / 2};
    const positions = new Map([[id, center]]);
    const available = Math.min(width, height) / 2;
    const elements = nodes.filter(node => node.id !== id && node.graphTier === 4).sort(byId);
    const neighbors = nodes.filter(node => node.id !== id && node.graphTier !== 4).sort(byId);
    const spokes = [];
    function addRings(items, inner, outer, stagger) {
      // Reserve more than one radial range only when targets need the extra room.
      const capacity = Math.max(6, Math.floor(turn * available * outer / 28));
      const rings = Math.ceil(items.length / capacity);
      let offset = 0;
      for (let ring = 1; ring <= rings; ring++) {
        const end = Math.round(items.length * (ring / rings) ** 2);
        const high = available * (inner + (outer - inner) * ring / rings);
        const low = Math.max(high * .59, available * (inner + (outer - inner) * (ring - 1) / rings));
        for (let i = offset; i < end; i++) {
          const fraction = (i - offset + (stagger + ring * .38) % 1) / (end - offset);
          spokes.push({id: items[i].id, low, high, index: i - offset, fraction});
        }
        offset = end;
      }
    }
    addRings(elements, .17, neighbors.length ? .51 : .8, 0);
    addRings(neighbors, elements.length ? .65 : .22, .87, .5);
    // Interleave rings so a long evidence edge cannot hide behind a short detail edge.
    spokes.sort((a, b) => a.fraction - b.fraction || byId(a, b));
    const phase = randomFor('focus/' + id)() * turn;
    spokes.forEach((spoke, i) => {
      const step = turn / spokes.length;
      positions.set(spoke.id, spokePoint(center, spoke.id, spoke.low, spoke.high, phase + i * step, step, spoke.index, phase));
    });
    if (compact) spaceCompactNodes(positions, width, height, id);
    return positions;
  }

  window.graphViewportLayout = {overview, focus};
})();
