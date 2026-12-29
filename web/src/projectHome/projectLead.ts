// A project's lead: the person accountable for it, its owner unless the owner names another.

import { useQuery } from "@tanstack/react-query";
import { getProject, projectByIdKey, type ProjectConfig } from "@/lib/projectsApi";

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

/**
 * The project owner's user id, from the project read navigation shares; `null` in single-user
 * mode, where nobody else could lead. A shared project names its owner apart from the viewer.
 */
export function useProjectOwnerId(projectId: string | null): string | null {
  const { data } = useQuery({
    queryKey: projectByIdKey(projectId),
    queryFn: ({ signal }) => getProject(projectId as string, signal),
    enabled: projectId !== null,
    staleTime: 30_000,
    retry: false,
  });
  return data?.owner_id ?? data?.user_id ?? null;
}
