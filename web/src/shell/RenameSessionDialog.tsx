import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { type Conversation, useRenameConversation } from "@/hooks/useConversations";
import { USER_SESSION_TITLE_MAX_CHARS } from "@/lib/sessionTitles";

/** Renames a session from a dialog, for surfaces without an inline title editor. */
export function RenameSessionDialog({
  conversation,
  open,
  onOpenChange,
  inputTestId = "rename-session-input",
}: {
  conversation: Conversation;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  inputTestId?: string;
}) {
  const rename = useRenameConversation();
  return (
    <RenameDialog
      name={conversation.title ?? ""}
      open={open}
      onOpenChange={onOpenChange}
      title="Rename session"
      label="Session name"
      maxLength={USER_SESSION_TITLE_MAX_CHARS}
      pending={rename.isPending}
      onRename={(title) => rename.mutate({ id: conversation.id, title })}
      inputTestId={inputTestId}
    />
  );
}

/** The rename dialog sessions and agents share; *onRename* gets a changed, trimmed name. */
export function RenameDialog({
  name,
  open,
  onOpenChange,
  title,
  label,
  maxLength,
  pending,
  onRename,
  inputTestId,
}: {
  name: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  label: string;
  maxLength: number;
  pending: boolean;
  onRename: (name: string) => void;
  inputTestId: string;
}) {
  const [value, setValue] = useState(name);
  const nameField = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) setValue(name);
  }, [name, open]);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = value.trim();
    if (trimmed && trimmed !== name) onRename(trimmed);
    onOpenChange(false);
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        // The name starts selected, so typing replaces it and → moves to its end to append.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          nameField.current?.focus();
          nameField.current?.select();
        }}
      >
        <form onSubmit={submit}>
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>Choose a short name that is easy to find later.</DialogDescription>
          </DialogHeader>
          <input
            ref={nameField}
            aria-label={label}
            data-testid={inputTestId}
            maxLength={maxLength}
            value={value}
            onChange={(event) => setValue(event.target.value)}
            onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
              if (event.key === "Escape") onOpenChange(false);
            }}
            className="mt-4 h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/50"
          />
          <DialogFooter className="mt-4 border-t-0 bg-transparent mobile-app:flex-col-reverse mobile-app:gap-1">
            <Button
              type="button"
              variant="ghost"
              className="mobile-touch-target mobile-app:w-full"
              onClick={() => onOpenChange(false)}
            >
              Cancel
            </Button>
            <Button
              type="submit"
              className="mobile-touch-target mobile-app:w-full"
              disabled={!value.trim() || pending}
            >
              Rename
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
