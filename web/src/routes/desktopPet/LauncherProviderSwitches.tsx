import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getLauncherAssistantProviders, setLauncherAssistantProviderEnabled } from "../../api/launcherAssistant";
import { VButton, VSwitch, useVToast } from "../../components/vui";
import styles from "./LauncherProviderSwitches.styles";

const providersKey = ["launcher-assistant", "providers"] as const;
const statusKey = ["launcher-assistant", "status"] as const;

export function LauncherProviderSwitches({ lang, disabled }: { lang: "zh" | "en"; disabled: boolean }) {
  const zh = lang === "zh";
  const client = useQueryClient();
  const { toast } = useVToast();
  const providers = useQuery({ queryKey: providersKey, queryFn: getLauncherAssistantProviders, retry: false });
  // A pending write also locks the menu if it is closed and reopened.
  const saving = useIsMutating({ mutationKey: providersKey }) > 0;
  const change = useMutation({
    mutationKey: providersKey,
    mutationFn: ({ providerId, enabled }: { providerId: string; enabled: boolean }) =>
      setLauncherAssistantProviderEnabled(providerId, enabled),
    onSuccess: (_, { enabled }) => {
      toast(enabled ? (zh ? "服务已启用" : "Service enabled") : (zh ? "服务已停用" : "Service disabled"), { tone: "success" });
    },
    onError: () => {
      toast(zh ? "服务状态未确认，请在助理空闲时重试。" : "Service change unconfirmed. Retry when the assistant is idle.", { tone: "danger" });
    },
    onSettled: async () => {
      // A lost receipt can still mean the configuration changed. Read both projections.
      await Promise.all([providersKey, statusKey].map(queryKey => client.invalidateQueries({ queryKey, exact: true })));
    },
  });
  return <section aria-label={zh ? "模型服务" : "Model services"} className={styles.panel} aria-busy={saving}>
    <strong className={styles.title}>{zh ? "模型服务" : "Model services"}</strong>
    <p className={styles.hint} role="status">{disabled
      ? (zh ? "助理正在工作，空闲后可更改。" : "Wait until the assistant is idle to make changes.")
      : saving ? (zh ? "正在保存…" : "Saving…")
        : (zh ? "更改会影响所有使用该服务的模型。" : "Changes affect every model using the service.")}</p>
    {providers.isPending ? <p className={styles.hint}>{zh ? "正在读取服务…" : "Loading services…"}</p>
      : providers.isError ? <div role="alert" className={styles.hint}>
        {zh ? "暂时无法读取服务状态。" : "Service status unavailable."}
        <VButton density="compact" variant="ghost" onPress={() => void providers.refetch()}>{zh ? "重试" : "Retry"}</VButton>
      </div>
      : !providers.data.length ? <p className={styles.hint}>{zh ? "请先在模型连接中添加服务。" : "Add a service in Model connection."}</p>
        : providers.data.map(row => <div key={row.providerId} className={styles.row}>
          <div className={styles.name}>{row.label}
            <span className={styles.count}>{zh ? `${row.modelCount} 个模型` : `${row.modelCount} models`}</span>
          </div>
          <VSwitch aria-label={row.label} isSelected={row.enabled} isDisabled={disabled || saving || providers.isFetching}
            onChange={enabled => change.mutate({ providerId: row.providerId, enabled })} />
        </div>)}
  </section>;
}
