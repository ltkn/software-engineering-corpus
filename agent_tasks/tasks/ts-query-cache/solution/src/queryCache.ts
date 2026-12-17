export type Entry<T> = { key: string; value: T; version: number };

export class QueryCache<T> {
  private entries = new Map<string, Entry<T>>();
  private nextVersion = 1;

  get(key: string): T | undefined {
    return this.entries.get(key)?.value;
  }

  set(key: string, value: T, version = this.nextVersion++): void {
    const current = this.entries.get(key);
    if (current && current.version > version) return;
    this.entries.set(key, { key, value, version });
  }

  invalidate(key: string): void {
    for (const k of [...this.entries.keys()]) {
      if (k === key || k.startsWith(key + ":")) this.entries.delete(k);
    }
  }

  snapshot(): Entry<T>[] {
    return [...this.entries.values()].map((e) => ({ ...e }));
  }
}
