import type { ComponentProps, MouseEvent } from "react";
import { isViewerLinkActivation } from "@/projectHome/projectFileViewerScope";
import { useProjectFileOpener } from "@/shell/FileViewerContext";

/**
 * A link to a project file. A plain click opens it in the workspace panel that hosts the
 * chat. Where no panel hosts it, or for any other click (a modified one that downloads), the
 * click goes to `onOtherClick` and then the anchor's own behavior.
 */
export function ProjectFileLink({
  projectId,
  fileId,
  anchor,
  onOtherClick,
}: {
  projectId: string;
  fileId: string;
  anchor: ComponentProps<"a">;
  onOtherClick?: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const openInPanel = useProjectFileOpener();
  const { onClick, ...rest } = anchor;
  return (
    <a
      {...rest}
      onClick={(event) => {
        onClick?.(event);
        if (event.defaultPrevented) return;
        if (!openInPanel || !isViewerLinkActivation(event, event.currentTarget)) {
          onOtherClick?.(event);
          return;
        }
        event.preventDefault();
        openInPanel(projectId, fileId);
      }}
    />
  );
}
