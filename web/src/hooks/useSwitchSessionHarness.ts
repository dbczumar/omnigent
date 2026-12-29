import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type SwitchHarnessResult, switchSessionHarness } from "@/lib/harnessSwitch";

/**
 * Switch a session to another built-in agent, e.g. `"codex-native"`.
 *
 * The mutation takes the agent id, so one hook instance serves every choice in
 * the picker. On success it refetches the session snapshot (which carries the
 * bound agent and composer state), the agent card, and the conversation list,
 * so they update even when the live `session.harness.switched` event is missed.
 *
 * @param sessionId - The session to switch, e.g. `"conv_abc123"`.
 * @returns A react-query mutation; `mutate(agentId)` or `mutateAsync(agentId)`.
 */
export function useSwitchSessionHarness(sessionId: string) {
  const queryClient = useQueryClient();
  return useMutation<SwitchHarnessResult, Error, string>({
    mutationFn: (agentId: string) => switchSessionHarness(sessionId, agentId),
    onSuccess: () => {
      // The `["session", id]` prefix also covers the snapshot's items queries.
      void queryClient.invalidateQueries({ queryKey: ["session", sessionId] });
      void queryClient.invalidateQueries({ queryKey: ["session-agent", sessionId] });
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });
}
