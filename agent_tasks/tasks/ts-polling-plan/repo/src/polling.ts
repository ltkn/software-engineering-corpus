export interface PollState {
  visible: boolean;
  focused: boolean;
  lastFetchedAt: number;
  now: number;
  intervalMs: number;
  staleMs: number;
}

export function nextPollDelay(s: PollState): number | null {
  if (s.focused && s.now - s.lastFetchedAt >= s.staleMs) return 0;
  return s.intervalMs - (s.now - s.lastFetchedAt);
}
