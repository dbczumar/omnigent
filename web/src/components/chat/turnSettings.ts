// Model and effort changes recorded in an assistant turn. Their receipts
// (`/model …`, `/effort …`) used to render as a one-line "Command model …"
// row under the reply, truncating the id; the reply's info popover shows them
// in full instead.

import { slashCommandDisplayName } from "@/lib/blocks";
import type { RenderItem } from "@/lib/renderItems";

/** The model and effort a turn switched to, when it ran those commands. */
export interface TurnSettings {
  model?: string;
  effort?: string;
}

type SettingKey = keyof TurnSettings;
type SlashCommandItem = Extract<RenderItem, { kind: "slash_command" }>;

// Acknowledgements Claude Code writes once a change applies, e.g.
// "Set model to Opus 5.5 and saved as your default for new sessions".
const ACKNOWLEDGEMENTS: Record<SettingKey, RegExp> = {
  model: /^Set model to\s+(.+?)(?:\s+and saved\b.*)?$/is,
  effort: /^Set effort level to\s+(.+?)(?:\s*[(:].*)?$/is,
};

function settingKey(item: RenderItem): SettingKey | null {
  if (item.kind !== "slash_command" || item.slashKind !== "command") return null;
  const name = slashCommandDisplayName(item.name).toLowerCase();
  return name === "model" || name === "effort" ? name : null;
}

/**
 * The value a receipt set, or null when it set none we can name. The
 * acknowledgement names what actually applied, so it wins over the typed
 * argument; output that isn't an acknowledgement (an error, a picker
 * message) means nothing applied. With no output yet, the argument stands.
 */
function settingValue(key: SettingKey, item: SlashCommandItem): string | null {
  const output = item.output?.trim();
  if (output) return output.match(ACKNOWLEDGEMENTS[key])?.[1]?.trim() || null;
  return item.arguments.trim() || null;
}

/**
 * Split a turn's items into what the reply body shows and the settings it
 * changed. A `/model` or `/effort` receipt leaves the body only when its value
 * resolves; one that failed or names nothing stays visible as before. The
 * last resolved value of each wins. Returns the input array unchanged when
 * nothing moves, so memoized consumers keep their identity.
 */
export function splitTurnSettings(items: RenderItem[]): {
  items: RenderItem[];
  settings: TurnSettings | null;
} {
  let kept: RenderItem[] | null = null;
  const settings: TurnSettings = {};
  items.forEach((item, index) => {
    const key = settingKey(item);
    const value = key ? settingValue(key, item as SlashCommandItem) : null;
    if (key && value) {
      settings[key] = value;
      kept ??= items.slice(0, index);
    } else {
      kept?.push(item);
    }
  });
  if (kept === null) return { items, settings: null };
  return { items: kept, settings };
}
