import { claudeModelNameFromId } from "@/lib/composerModelLabel";

// Words a readable name keeps in capitals, wherever they appear in an id.
const UPPERCASE_WORDS = new Set(["gpt", "oss", "llm"]);

/** An id without its provider route, catalog namespace, release date or provider revision:
 *  ``"us.anthropic.claude-sonnet-4-5-20250929-v1:0"`` becomes ``"claude-sonnet-4-5"``. */
function bareModelId(modelId: string): string {
  return modelId
    .slice(modelId.lastIndexOf("/") + 1)
    .replace(/^(?:[a-z_]+\.)+(?=[a-z])/i, "")
    .replace(/-v\d+:\d+$/i, "")
    .replace(/(?:[-@]\d{8}|-\d{4}-\d{2}-\d{2})$/, "");
}

/** A model id spelled as words: ``"gpt-5.2-codex"`` reads "GPT-5.2 Codex" and
 *  ``"my-custom-finetune-v2"`` reads "My Custom Finetune v2". */
function readableModelId(id: string): string {
  const words: string[] = [];
  for (const part of id.split(/[-_\s]+/).filter(Boolean)) {
    const previous = words.at(-1);
    // "4-5" is version 4.5, and a version right after "GPT" joins it with a hyphen.
    if (previous !== undefined && /^\d+$/.test(part) && /\d$/.test(previous)) {
      words[words.length - 1] = `${previous}.${part}`;
    } else if (previous === "GPT" && /^\d/.test(part)) {
      words[words.length - 1] = `GPT-${part}`;
    } else if (UPPERCASE_WORDS.has(part.toLowerCase())) {
      words.push(part.toUpperCase());
    } else if (/^[a-z]{2,}/i.test(part)) {
      words.push(part.charAt(0).toUpperCase() + part.slice(1));
    } else {
      words.push(part);
    }
  }
  return words.join(" ");
}

/** The name the Usage page shows for a model id: "Claude Opus 5.5" for a stock Claude id,
 *  else the id spelled as words. A 1M-context variant keeps "1M" on the end. */
export function usageModelName(modelId: string): string {
  const raw = modelId.trim();
  if (!raw) return "Unknown";
  const extendedContext = /\[1m\]$/i.test(raw);
  const id = bareModelId(raw.replace(/\[1m\]$/i, ""));
  const suffix = extendedContext ? " 1M" : "";
  const name = claudeModelNameFromId(id) ?? readableModelId(id);
  return (name || raw) + suffix;
}
