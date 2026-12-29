import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchAgentConfigWorkspace } from "../../api/agents";
import { queryKeys } from "../../api/queryKeys";
import type { RoleModel } from "../../api/types/genericTeamWorkflow";
import { VButton, VCheckbox, VDialog, VSelect } from "../../components/vui";
import styles from "./RoleModels.styles";

type Models = Record<string, RoleModel>;
type Props = {
  zh: boolean;
  roles: { id: string; label: string }[];
  value: Models;
  onApply: (models: Models, review: boolean) => void;
  previous?: RoleModel | null;
  independent?: boolean;
};

export function RoleModels(props: Props) {
  const [open, setOpen] = useState(false);
  const configured = Object.keys(props.value).length > 0;
  return <>
    <VButton variant="secondary" onPress={() => setOpen(true)}>
      {props.zh ? "角色模型" : "Role models"}{configured ? (props.zh ? " · 已配置" : " · Set") : ""}
    </VButton>
    {open && <Editor {...props} close={() => setOpen(false)}/>}
  </>;
}

function Editor({ zh, roles, value, onApply, previous, independent, close }: Props & { close: () => void }) {
  const t = (cn: string, en: string) => zh ? cn : en;
  const [draft, setDraft] = useState(value);
  const [review, setReview] = useState(Boolean(independent));
  const multi = roles.length > 1;
  const query = useQuery({
    queryKey: queryKeys.agentConfigWorkspace(),
    queryFn: () => fetchAgentConfigWorkspace({ includeRuntime: false }),
    staleTime: 60_000,
  });
  const choices = (query.data?.agentModelChoices ?? []).filter(m => m.runtimeSelectable && m.slotCompatibility?.dialogue?.allowed !== false);
  const options = choices.map(m => ({ id: m.modelRef, label: m.label || m.modelRef, description: m.modelRef }));
  const upstream = (ref: string) => {
    const m = choices.find(m => m.modelRef === ref);
    return (m?.upstreamId || m?.model || ref).toLowerCase().split("/").pop();
  };
  const refs = (policy?: RoleModel | null) => policy ? [policy.modelRef, ...(policy.escalateTo ? [policy.escalateTo] : [])] : [];
  const invalid = roles.some(({ id }) => !draft[id] || refs(draft[id]).some(ref => !options.some(o => o.id === ref)));
  const reviewer = multi ? draft.reviewer : review && draft[roles[0].id];
  const authors = multi ? roles.filter(r => r.id !== "reviewer").flatMap(r => refs(draft[r.id])) : refs(previous);
  const conflict = reviewer && ((!multi && !previous) || refs(reviewer).some(ref => authors.map(upstream).includes(upstream(ref))));
  const apply = (models: Models, check: boolean) => { onApply(models, check); close(); };
  return <VDialog open size="lg" title={t("角色模型", "Role models")} onOpenChange={v => { if (!v) close(); }}
    description={multi
      ? t("仅本批生效。连续两个实测方案无收益时切换到指定的更强模型，独立评审须用另一种模型。", "This batch only. Upgrade after two measured misses. Review with a different model.")
      : t("仅限无工具、不能派生任务的成员。报告无进展并提供证据时，最多升级一次。升级和复核使用结构化结果。", "Text-only members without delegation. One upgrade on evidence of no progress. Review and escalation use structured results.")}
    footer={<>
      <VButton variant="ghost" onPress={() => apply({}, false)}>{t("沿用成员默认", "Use member defaults")}</VButton>
      <VButton variant="primary" isDisabled={invalid || !!conflict} onPress={() => apply(draft, review)}>{t("应用", "Apply")}</VButton>
    </>}>
    <div className={styles.body}>
      <div className={styles.head} aria-hidden="true">
        <span>{t("角色", "Role")}</span><span>{t("基础模型", "Base model")}</span><span>{t("停滞时升级到", "Upgrade on stall")}</span>
      </div>
      {query.isPending ? t("正在读取可用模型…", "Loading models…") : !options.length ? t("没有可用模型，请检查模型设置。", "Check model settings.") : roles.map(({ id, label }) => {
        const current = draft[id];
        const base = t("基础模型", "Base model");
        const upgrade = t("停滞时升级到", "Upgrade on stall");
        return <div key={id} className={styles.row}>
          <strong className={styles.label}>{label}</strong>
          <div className={styles.cell}><span className={styles.mobile}>{base}</span>
            <VSelect aria-label={label + " " + base} placeholder={base} selectedKey={current?.modelRef ?? null}
              options={options} onSelectionChange={key => { if (key) setDraft({ ...draft, [id]: { modelRef: String(key) } }); }}/>
          </div>
          <div className={styles.cell}><span className={styles.mobile}>{upgrade}</span>
            <VSelect aria-label={label + " " + upgrade} isDisabled={!current} selectedKey={current?.escalateTo || "off"}
              options={[{ id: "off", label: t("不自动升级", "No upgrade") }, ...options.filter(o => upstream(o.id) !== upstream(current?.modelRef ?? ""))]}
              onSelectionChange={key => { if (key && current) setDraft({ ...draft, [id]: { ...current, escalateTo: key === "off" ? null : String(key) } }); }}/>
          </div>
        </div>;
      })}
      {!multi && (previous || review) && <VCheckbox isSelected={review} onChange={setReview}>{t("独立复核上一步", "Independently review the previous step")}</VCheckbox>}
      {conflict && <p role="alert">{t("请给复核成员选择与执行方及升级目标不同的模型。", "Select a different reviewer model, including upgrades.")}</p>}
    </div>
  </VDialog>;
}
