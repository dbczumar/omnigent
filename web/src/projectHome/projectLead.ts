// A project's lead: the person accountable for it, its owner unless the owner names another.

import { useQuery } from "@tanstack/react-query";
import { getProject, projectByIdKey, type ProjectConfig } from "@/lib/projectsApi";
import { retryTransientErrors } from "@/lib/queryRetry";

/** The lead stored in *config*, or `null` when it names none and the owner leads. */
export function storedProjectLead(config: Pick<ProjectConfig, "lead"> | undefined): string | null {
  // The server stores config untyped, so ignore a malformed lead.
  const lead = config?.lead;
  return typeof lead === "string" && lead.trim() !== "" ? lead.trim() : null;
}

/** The project's lead: the stored one, else *ownerId*; `null` when neither is known. */
export function projectLeadId(
  config: Pick<ProjectConfig, "lead"> | undefined,
  ownerId: string | null | undefined,
): string | null {
  return storedProjectLead(config) ?? ownerId ?? null;
}

/** What the project read navigation shares says about a project's header. */
export interface ProjectHeaderRead {
  /** The owner's user id; `null` in single-user mode, where nobody else could lead. */
  ownerId: string | null;
  /** A shared project's header facts from its owner's config; `undefined` for the viewer's own. */
  sharedConfig: Pick<ProjectConfig, "lead" | "target_date"> | undefined;
}

/**
 * The owner, and for a shared project the header facts from its owner's config: its viewer
 * gets them only from this read. The viewer's own project reads its config elsewhere, which
 * a settings save updates first.
 */
export function useProjectHeaderRead(projectId: string | null): ProjectHeaderRead {
  const { data } = useQuery({
    queryKey: projectByIdKey(projectId),
    queryFn: ({ signal }) => getProject(projectId as string, signal),
    enabled: projectId !== null,
    staleTime: 30_000,
    retry: retryTransientErrors,
  });
  return {
    ownerId: data?.owner_id ?? data?.user_id ?? null,
    sharedConfig: data?.shared === true ? data.config : undefined,
  };
}
