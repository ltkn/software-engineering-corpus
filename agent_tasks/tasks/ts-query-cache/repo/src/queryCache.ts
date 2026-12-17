export type Entry<T> = { key: string; value: T; version: number };

export class QueryCache<T> {
  private entries = new Map<string, Entry<T>>();
  private nextVersion = 1;

  get(key: string): T | undefined {
    return this.entries.get(key)?.value;
  }

  set(key: string, value: T, version = this.nextVersion++): void {
    // BUG: an older in-flight response replaces a newer cached value.
    const current = this.entries.get(key);
    if (current && current.version < version) return;
    this.entries.set(key, { key, value, version });
  }

  invalidate(key: string): void {
    // BUG: only removes the exact key, not keys sharing the prefix.
    this.entries.delete(key);
  }

  snapshot(): Entry<T>[] {
    return [...this.entries.values()].map((e) => ({ ...e }));
  }
}
