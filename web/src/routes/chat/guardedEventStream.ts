import { fetchWithControl } from "../../api/chat";
import { readGuardedEventStream, type GuardedEventStreamOptions } from "../../api/guardedEventStream";

export { parseGuardedSseFrame, type GuardedSseFrame } from "../../api/guardedEventStream";

export function consumeGuardedEventStream(options: GuardedEventStreamOptions): Promise<void> {
  return readGuardedEventStream(options, fetchWithControl);
}
