/** Older desktop builds omit the capability. Only an explicit denial
 * distinguishes an unsupported host from a missing or unhealthy bridge. */
export function assistantHostUnsupported(): boolean {
  const bridge = (globalThis as { vibelutionLauncherAssistant?: { hostSupported?: boolean } }).vibelutionLauncherAssistant;
  return bridge?.hostSupported === false;
}
