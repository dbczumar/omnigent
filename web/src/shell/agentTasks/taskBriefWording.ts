/**
 * Returns the server-supplied task progress brief as-is.
 * v2 servers emit clean sub-task wording directly, avoiding client-side regex
 * rewriting of English prose.
 */
export function currentBriefWording(text: string): string {
  return text;
}
