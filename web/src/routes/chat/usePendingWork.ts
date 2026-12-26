import { useQuery } from "@tanstack/react-query";
import { fetchPendingWork } from "../../api/personalAssistant";
import { usePageVisibility } from "../../app/pollingPolicy";

export function usePendingWork(enabled = true) {
  const visible = usePageVisibility();
  return useQuery({
    queryKey: ["personal-assistant", "pending-work"],
    queryFn: ({ signal }) => fetchPendingWork(signal),
    enabled: enabled && visible,
    staleTime: 10_000,
    refetchInterval: visible ? 15_000 : false,
    retry: 1,
  });
}
