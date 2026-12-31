export const CHAT_COLUMN_WIDTH =
  "chat-column max-w-[var(--chat-column-width)] [--chat-column-width:48rem] min-[1921px]:[--chat-column-width:56rem] min-[2561px]:[--chat-column-width:clamp(64rem,40vw,100rem)]";

/** The transcript's desktop side padding. The left keeps the column's 1.75rem
 *  minimum gutter; the right keeps 3.25rem so the jump-to-first-message button
 *  (right-5, size-7) always sits beside the text, never over it. */
export const CHAT_TRANSCRIPT_DESKTOP_PADDING =
  "md:pl-[clamp(0px,calc((var(--chat-column-width)+3.5rem-100cqi)*0.5),1.75rem)] md:pr-[clamp(0px,calc(var(--chat-column-width)*0.5+3.25rem-50cqi),3.25rem)]";
