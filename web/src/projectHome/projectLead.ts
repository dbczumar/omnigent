// A project's lead: the person accountable for it, its owner unless the owner names another.

import { useQuery } from "@tanstack/react-query";
import { getProject, type ProjectConfig } from "@/lib/projectsApi";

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

/** The project owner's user id; `null` in single-user mode, where nobody else could lead. */
export function useProjectOwnerId(projectId: string | null): string | null {
  const { data } = useQuery({
    queryKey: ["project-owner", projectId],
    queryFn: async ({ signal }) => {
      const project = await getProject(projectId as string, signal);
      // A shared project names its owner apart from the caller.
      return project.owner_id ?? project.user_id ?? null;
    },
    enabled: projectId !== null,
    // A project never changes owner.
    staleTime: Infinity,
  });
  return data ?? null;
}
