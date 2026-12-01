// The project store: ONE state object, changed only through set(). Keeps undo/redo history.
//
//   store.set(p => { p.start = 3 })                 // change + 1 undo step
//   store.set(p => { l.x = .5 }, { key: 'drag:7' })  // same key within 1 s = one undo step (drags, sliders)
//   store.set(p => { ... }, { history: false })      // no undo step (e.g. upload info)
//   store.undo(); store.redo(); store.subscribe(fn)
//
// normalize(next, prev): optional, runs after every set() and replace() on the new state, so
// things that belong together stay in step (see clips.js). Its changes are part of the same undo step.

export function createStore(initial, { limit = 50, normalize = null } = {}) {
  let state = initial;
  let past = [], future = [];
  let lastKey = null, lastTime = 0;
  const subs = new Set();
  const emit = (why) => subs.forEach((fn) => fn(state, why));

  return {
    get: () => state,

    set(fn, { history = true, key = null } = {}) {
      const draft = structuredClone(state);
      const r = fn(draft);
      const next = r === undefined ? draft : r;
      normalize?.(next, state);
      if (history) {
        const now = performance.now();
        const sameGesture = key && key === lastKey && now - lastTime < 1000;
        if (!sameGesture) {
          past.push(state);
          if (past.length > limit) past.shift();
        }
        future = [];
        lastKey = key; lastTime = now;
      }
      state = next;
      emit('set');
    },

    undo() {
      if (!past.length) return false;
      future.push(state); state = past.pop(); lastKey = null;
      emit('undo');
      return true;
    },
    redo() {
      if (!future.length) return false;
      past.push(state); state = future.pop(); lastKey = null;
      emit('redo');
      return true;
    },
    canUndo: () => past.length > 0,
    canRedo: () => future.length > 0,

    /** Load a whole new project (clears the history). */
    replace(next) {
      if (next) normalize?.(next, null);
      state = next; past = []; future = []; lastKey = null;
      emit('replace');
    },

    subscribe(fn) { subs.add(fn); return () => subs.delete(fn); },
  };
}
