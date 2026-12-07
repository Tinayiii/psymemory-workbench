/* Seeded, bounded motion for the throwaway graph. No layout or identity changes. */
(() => {
  const TAU = Math.PI * 2;
  function randomFor(id) {
    let seed = 2166136261;
    for (const character of id) seed = Math.imul(seed ^ character.charCodeAt(0),16777619) >>> 0;
    return () => {
      seed = (Math.imul(1664525,seed) + 1013904223) >>> 0;
      return seed / 4294967296;
    };
  }
  function create(node) {
    const random = randomFor(node.id),event = node.level === 'event',l2 = node.level === 'l2';
    const state = {
      elapsed:0,
      breathPeriod:(event ? 3.8 : l2 ? 6 : 4.2) + random() * (event ? 4 : 4.5),
      floatPeriod:(event ? 8 : l2 ? 13 : 9) + random() * (event ? 8 : 7),
      phase:random() * TAU,floatPhase:random() * TAU,
      amplitudeX:(event ? 1.5 : l2 ? 1 : .4) + random() * (event ? 1.1 : .7),
      amplitudeY:(event ? 2.2 : l2 ? 1.8 : .7) + random() * (event ? 1.4 : 1),
      x:0,y:0,brightness:1,glow:1,glowScale:1
    };
    return state;
  }
  function sample(state) {
    const breath = state.elapsed / state.breathPeriod * TAU + state.phase;
    const drift = state.elapsed / state.floatPeriod * TAU + state.floatPhase;
    state.x = Math.sin(drift * .73) * state.amplitudeX;
    state.y = Math.sin(drift) * state.amplitudeY;
    state.brightness = .96 + .07 * Math.sin(breath) + .015 * Math.sin(breath * 2.17 + state.phase);
    state.glow = .83 + .15 * Math.sin(breath) + .035 * Math.sin(breath * 1.63 + state.phase);
    state.glowScale = 1 + .035 * Math.sin(breath);
    return state;
  }
  function advance(state,seconds,paused = false) {
    if (!paused) {state.elapsed += Math.max(0,Math.min(seconds,.08));sample(state);}
    return state;
  }
  window.networkReferenceMotion = {create,sample,advance,randomFor};
})();
