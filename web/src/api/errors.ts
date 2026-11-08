import { isFetchJsonHttpError } from "./client";

/** Transport status for domain presentation; routes do not depend on the client. */
export function httpErrorStatus(error: unknown): number | undefined {
  return isFetchJsonHttpError(error) ? error.status : undefined;
}
