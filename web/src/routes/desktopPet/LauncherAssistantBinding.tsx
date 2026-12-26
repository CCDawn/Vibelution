import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient, useMutation } from "@tanstack/react-query";

import { getLauncherAssistantStatus, setLauncherAssistantModel } from "../../api/launcherAssistant";
import { VButton } from "../../components/vui";
import styles from "./LauncherAssistantBinding.styles";
import { LauncherAssistantModelControl } from "./LauncherAssistantModelControl";
import { launcherAssistantErrorText, launcherAssistantModelSetupState } from "./launcherAssistantModel";

/** A provider draft and the assistant's live dialogue binding have separate owners. */
export function LauncherAssistantBinding({
  lang, disabled, onBound, onVerified,
}: {
  lang: "zh" | "en";
  disabled: boolean;
  onBound?: (modelId: string) => void;
  onVerified?: (modelId: string) => void;
}) {
  const zh = lang === "zh";
  const [opened, setOpened] = useState(false);
  const client = useQueryClient();
  const live = useQuery({
    queryKey: ["launcher-assistant", "model-binding"],
    queryFn: () => getLauncherAssistantStatus(),
    enabled: opened,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const change = useMutation({
    retry: false,
    mutationFn: async (modelId: string) => {
      const owner = live.data?.assistant;
      const receipt = await setLauncherAssistantModel(modelId);
      void client.invalidateQueries({ queryKey: ["launcher-assistant", "status"], exact: true });
      const after = await live.refetch();
      if (!owner || after.isError || after.data?.assistant.agentId !== owner.agentId
          || after.data.assistant.directSessionId !== owner.directSessionId
          || after.data.settings?.modelId !== receipt.modelId) {
        throw new Error(zh ? "尚未核实切换结果，请刷新助理模型。" : "Switch unconfirmed. Refresh the assistant model.");
      }
      onBound?.(receipt.modelId);
      return receipt.modelId;
    },
  });
  const settings = live.data?.settings;
  const current = settings?.modelId ?? "";
  const display = current || (zh ? "未绑定模型" : "No model bound");
  const choices = settings?.modelChoices ?? [];
  const primary = choices.find(row => row.isDefault);
  const reading = live.isFetching || change.isPending;
  const verifiedModelId = opened && !live.isFetching && !live.isError && settings?.ok
    && launcherAssistantModelSetupState(settings.modelId, settings.modelChoices) === "ready"
    ? String(settings.modelId ?? "").trim() : "";
  const onVerifiedRef = useRef(onVerified);
  onVerifiedRef.current = onVerified;
  useEffect(() => {
    if (verifiedModelId) onVerifiedRef.current?.(verifiedModelId);
  }, [live.dataUpdatedAt, verifiedModelId]);
  return <div className={styles.root}>
    <strong>{zh ? "个人助理" : "Personal assistant"}</strong>
    {opened && !live.isError && settings?.ok ? <>
      <LauncherAssistantModelControl lang={lang} modelId={current} modelDisplay={display}
        choices={choices} pending={reading} selectionDisabled={disabled}
        onModelChange={modelId => change.mutate(modelId)} />
      <span className={styles.binding}>
        {zh ? "当前绑定 " : "Bound to "}{display}
        {primary && <>{zh ? " · 默认模型 " : " · Default "}{primary.modelId}</>}
      </span>
    </> : null}
    <VButton variant="ghost" density="compact" isDisabled={reading}
      onPress={() => { change.reset(); if (opened) void live.refetch(); else setOpened(true); }}>
      {opened ? (zh ? "刷新助理模型" : "Refresh model") : (zh ? "查看助理模型" : "View assistant model")}
    </VButton>
    {opened && <span role="status" className={styles.message}>
      {reading ? (zh ? "正在核对…" : "Checking…")
        : live.isError || !settings?.ok ? (zh ? "暂时无法读取助理模型，请检查助理是否已启动。" : "Check that the assistant is running.")
        : change.error ? launcherAssistantErrorText(change.error, lang)
        : change.data === current ? (zh ? "已核实切换，下一轮使用此模型。" : "Switch verified for the next turn.")
        : disabled ? (zh ? "请先完成服务商设置并重启助理。" : "Finish provider setup and restart the assistant first.")
        : (zh ? "切换仅影响个人助理，不会修改默认模型。" : "Switching leaves the default model unchanged.")}
    </span>}
  </div>;
}
