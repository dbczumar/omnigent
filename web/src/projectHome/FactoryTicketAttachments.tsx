import { useState } from "react";
import { infiniteQueryOptions, useInfiniteQuery } from "@tanstack/react-query";
import { factoryFilesUnsupported, factoryKeys, listTicketAttachments } from "@/lib/factoryApi";
import { isRetryableRequestError } from "@/lib/queryRetry";
import { LEVEL_EDIT, LEVEL_READ } from "@/lib/permissionsApi";
import {
  FilePages,
  ProjectFileRow,
  ProjectFileUpload,
  fileReadDenied,
  type ProjectFileAction,
} from "./ProjectFiles";
import { ProjectLinkCreate } from "./ProjectLinks";
import { ProjectFileViewer } from "./ProjectFileViewer";
import { cn } from "@/lib/utils";
import { TICKET_SECTION_HEADING_CLASS } from "./factoryBoardStyles";

import { ticketSectionMountOptions } from "./ticketSectionMountOptions";

export function factoryTicketAttachmentsOptions(projectId: string, ticketId: string) {
  return infiniteQueryOptions({
    queryKey: factoryKeys.ticketAttachments(projectId, ticketId),
    queryFn: ({ pageParam }) => listTicketAttachments(projectId, ticketId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    retry: (failures, error) => failures < 3 && isRetryableRequestError(error),
  });
}

export function FactoryTicketAttachments({
  projectId,
  ticketId,
  canEdit,
  openedAt,
  level = canEdit ? LEVEL_EDIT : LEVEL_READ,
  title = "Attachments",
  emptyText = "No attachments loaded.",
}: {
  projectId: string;
  ticketId: string;
  canEdit: boolean;
  openedAt?: number;
  level?: number;
  /** In an agent's chat, a task's attachments are the files its agent made. */
  title?: string;
  emptyText?: string;
}) {
  const [fileDialog, setFileDialog] = useState<{ id: string; action: ProjectFileAction } | null>(
    null,
  );
  const openFile = (id: string, action: ProjectFileAction = "view") =>
    setFileDialog({ id, action });
  const attachments = useInfiniteQuery({
    ...factoryTicketAttachmentsOptions(projectId, ticketId),
    ...ticketSectionMountOptions(openedAt),
  });
  const accessLost = fileReadDenied(attachments.error);
  const entries = accessLost
    ? []
    : (attachments.data?.pages.flatMap((page) => page.data) ?? []).filter(
        (entry) => entry.file !== null || !!entry.output.file_id,
      );
  if (factoryFilesUnsupported(attachments.error)) return null;
  return (
    <section aria-label={title} className="flex flex-col gap-3">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <h3 className={cn("min-w-0 flex-1 self-center", TICKET_SECTION_HEADING_CLASS)}>{title}</h3>
        {canEdit && !accessLost && (
          <div className="flex flex-wrap items-start gap-1">
            <ProjectFileUpload projectId={projectId} ticketId={ticketId} variant="ghost" />
            <ProjectLinkCreate projectId={projectId} ticketId={ticketId} variant="ghost" />
          </div>
        )}
      </div>
      {entries.length > 0 && (
        <ul className="divide-y rounded-lg border group-data-[columns=2]/ticket:[&_li>button:first-child]:grid group-data-[columns=2]/ticket:[&_li>button:first-child]:grid-cols-[auto_auto_minmax(0,1fr)] group-data-[columns=2]/ticket:[&_li>button:first-child]:gap-x-3 group-data-[columns=2]/ticket:[&_li>button:first-child]:gap-y-0.5 group-data-[columns=2]/ticket:[&_li>button:first-child>svg]:row-span-2 group-data-[columns=2]/ticket:[&_li>button:first-child>span]:col-start-2 group-data-[columns=2]/ticket:[&_li>button:first-child>span:first-of-type]:col-span-2 group-data-[columns=2]/ticket:[&_li>button:first-child>span:last-child]:col-start-3 group-data-[columns=2]/ticket:[&_li>button:first-child>span]:truncate group-data-[columns=2]/ticket:[&_li>button:first-child>span]:text-left">
          {entries.map((entry) =>
            entry.file ? (
              <ProjectFileRow
                key={entry.event_id}
                file={entry.file}
                onOpen={openFile}
                canEdit={canEdit}
                showTicketLink={false}
              />
            ) : (
              <li key={entry.event_id} className="p-3 text-sm text-muted-foreground">
                {entry.output.title || entry.output.filename || "Attachment"} — File no longer
                available
              </li>
            ),
          )}
        </ul>
      )}
      {!attachments.isPending && !attachments.isError && entries.length === 0 && (
        <p className="text-sm text-muted-foreground">{emptyText}</p>
      )}
      <FilePages query={attachments} label="attachments" />
      {fileDialog && !accessLost && (
        <ProjectFileViewer
          key={fileDialog.id}
          projectId={projectId}
          fileId={fileDialog.id}
          initialAction={fileDialog.action}
          level={level}
          onClose={() => setFileDialog((current) => (current === fileDialog ? null : current))}
          onDeleted={(deletedId) =>
            setFileDialog((current) => (current?.id === deletedId ? null : current))
          }
        />
      )}
    </section>
  );
}
