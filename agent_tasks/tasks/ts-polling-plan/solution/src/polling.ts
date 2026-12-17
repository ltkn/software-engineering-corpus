export interface PollState {
  visible: boolean;
  focused: boolean;
  lastFetchedAt: number;
  now: number;
  intervalMs: number;
  staleMs: number;
}

export function nextPollDelay(s: PollState): number | null {
  if (!s.visible) return null;
  const age = s.now - s.lastFetchedAt;
  if (s.focused && age >= s.staleMs) return 0;
  return Math.max(0, s.intervalMs - age);
}
