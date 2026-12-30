import { randomUUID } from "./randomUUID";

export const CLIENT_CREATE_TOKEN_LABEL = "omnigent.client_create_token";
export const TEMP_CONV_ID_PREFIX = "temp:";

export function isTempConvId(id: string | null | undefined): boolean {
  return typeof id === "string" && id.startsWith(TEMP_CONV_ID_PREFIX);
}

export function newTempConversation(): { id: string; token: string } {
  const token = randomUUID().replaceAll("-", "").toLowerCase();
  return { id: `${TEMP_CONV_ID_PREFIX}${token}`, token };
}

// Real id → the temp id it replaced, so display state can treat a chat's first
// send as one chat rather than a switch between two.
const tempIdByRealId = new Map<string, string>();
// Only a chat's first moments need the link; bound it, dropping the oldest.
const MAX_HYDRATED_TEMP_IDS = 200;

export function recordTempConvHydrated(tempId: string, realId: string): void {
  tempIdByRealId.delete(realId);
  tempIdByRealId.set(realId, tempId);
  if (tempIdByRealId.size > MAX_HYDRATED_TEMP_IDS) {
    const oldest = tempIdByRealId.keys().next().value;
    if (oldest !== undefined) tempIdByRealId.delete(oldest);
  }
}

/** The id a chat started under: the temp id a real one replaced, else *id* itself. */
export function originalConvId(id: string | null): string | null {
  return id === null ? null : (tempIdByRealId.get(id) ?? id);
}
