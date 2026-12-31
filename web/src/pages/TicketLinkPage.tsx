import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { PaneLoading } from "@/components/PageLoading";
import { getTicketByNumber } from "@/lib/factoryApi";
import { getProject } from "@/lib/projectsApi";
import { ApiError } from "@/lib/apiError";
import { retryTransientErrors } from "@/lib/queryRetry";
import { useNavigate, useParams } from "@/lib/routing";
import {
  PROJECT_ID_PARAM,
  projectHomePath,
  projectTicketPanelSearch,
} from "@/projectHome/projectHomeNavigation";
import { NotFoundPage, TaskNotFound } from "./NotFoundPage";

export function TicketLinkPage() {
  const { projectId = "", ticketRef = "" } = useParams<{
    projectId: string;
    ticketRef: string;
  }>();
  const valid = /^T-[1-9][0-9]{0,14}$/.test(ticketRef);
  const navigate = useNavigate();
  const found = useQuery({
    queryKey: ["factory-ticket-number", projectId, ticketRef],
    queryFn: async ({ signal }) => {
      const ticket = await getTicketByNumber(projectId, ticketRef, signal);
      signal.throwIfAborted();
      const project = await getProject(projectId);
      return { ticket, project };
    },
    enabled: valid,
    // A missing or refused task stays so; a transient failure is tried again first.
    retry: retryTransientErrors,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  useEffect(() => {
    if (!found.data) return;
    const { ticket, project } = found.data;
    void navigate(
      `${projectHomePath(project.name)}${projectTicketPanelSearch(
        ticket.id,
        new URLSearchParams({ [PROJECT_ID_PARAM]: projectId }),
      )}`,
      { replace: true },
    );
  }, [found.data, navigate, projectId]);

  // A missing task, or one on a board this person can't read, reads as not found.
  const missing =
    !valid ||
    (found.error instanceof ApiError && (found.error.status === 403 || found.error.status === 404));
  if (missing) return <TaskNotFound />;
  return found.isError ? <NotFoundPage /> : <PaneLoading />;
}
