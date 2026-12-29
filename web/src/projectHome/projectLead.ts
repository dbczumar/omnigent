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
 * The project's lead, from *config* when the viewer has it, else from the project read
 * navigation shares: a shared project's viewer gets the lead and owner only from that read.
 * `null` in single-user mode, where nobody else could lead.
 */
export function useProjectLeadId(
  projectId: string | null,
  config: Pick<ProjectConfig, "lead"> | undefined,
): string | null {
  const { data } = useQuery({
    queryKey: projectByIdKey(projectId),
    queryFn: ({ signal }) => getProject(projectId as string, signal),
    enabled: projectId !== null,
    staleTime: 30_000,
    retry: false,
  });
  const ownerId = data?.owner_id ?? data?.user_id ?? null;
  return projectLeadId(config, null) ?? projectLeadId(data?.config, ownerId);
}
