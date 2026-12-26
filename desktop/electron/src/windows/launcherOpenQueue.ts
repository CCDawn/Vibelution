/** Keep one presentation per destination. A different destination waits for
 * the in-flight one, including when the previous navigation failed. */
export function queueLauncherOpens<T extends string, R>(present: (target: T) => Promise<R>) {
  const pending = new Map<T, Promise<R>>();
  let tail: Promise<R> | undefined;
  return (target: T): Promise<R> => {
    const existing = pending.get(target);
    if (existing) return existing;
    const start = () => present(target);
    const operation = tail ? tail.then(start, start) : start();
    pending.set(target, operation);
    tail = operation;
    const settle = () => {
      pending.delete(target);
      if (tail === operation) tail = undefined;
    };
    operation.then(settle, settle);
    return operation;
  };
}
