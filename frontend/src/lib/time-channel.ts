/**
 * The playhead, passed from the player to whatever follows it (the transcript) without
 * re-rendering the page in between. Read it with `useSyncExternalStore(subscribe, get)`.
 */
export interface TimeChannel {
  set: (seconds: number) => void;
  get: () => number;
  subscribe: (listener: () => void) => () => void;
}

export function createTimeChannel(): TimeChannel {
  let seconds = 0;
  const listeners = new Set<() => void>();
  return {
    set: (value) => {
      seconds = value;
      listeners.forEach((listener) => listener());
    },
    get: () => seconds,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
