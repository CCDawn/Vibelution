import { useId, useRef, useState } from "react";
import {
  VActionGroup, VButton, VConfirmDialog, VDialog, VFieldRow, VInput,
  VSection, VStack, VStringSelect, VSwitch,
} from "../../components/vui";
import type {
  BrowserAccountOperation, BrowserAccounts, BrowserProfile, BrowserState, KaggleVerification,
} from "../../api/launcherAssistantBrowser";

import styles from "./BrowserAccountsPanel.styles";

const CREATE_KINDS = ["account", "project", "temporary"] as const;
const SUPPORTED_KAGGLE_SLUGS = ["santa-2026", "squares-in-squares", "playground-series-s6e12"];

const COPY = {
  zh: {
    title: "浏览器账号",
    description: "各资料分别保存网站登录状态。你可以为每份资料单独授权 Agent。",
    profile: "浏览器资料", select: "选择资料", active: "当前使用", switch: "切换到此资料",
    closeTabs: "切换资料或清除当前资料的网站数据前，请先关闭全部网页标签。",
    allowAgent: "允许 Agent 使用此资料",
    clear: "清除网站数据", confirmClear: "确认清除", cancel: "取消",
    clearDescription: (label: string) => `将清除「${label}」的网站数据，包括登录状态和本地存储。`,
    cleared: "网站数据已清除。",
    newProfile: "新建资料", kind: "资料类型", name: "资料名称", create: "创建资料",
    kinds: { global: "全局", account: "账号", project: "项目", temporary: "临时" },
    kaggle: "Kaggle 网页与 API 核验", account: "预期用户名", slug: "比赛 slug", supportedSlugs: "仅支持",
    check: "核验 Kaggle", web: "当前网页账号", api: "本机 API 账号", entered: "参赛状态",
    webHint: "核验前请在 Kaggle 网页展开个人菜单（Your/My Profile）。",
    apiScope: "API 仅核验本机的 Kaggle 官方授权。切换资料、切换标签或导航后，核验结果将清除。",
    statuses: { match: "匹配", mismatch: "不匹配", unknown: "无法确认" },
    enteredYes: "已参赛", enteredNo: "未参赛", checkedAt: "核验时间",
    operationFailed: "账号操作未完成，请重试。", checkUnavailable: "未取得当前页面的核验结果，请重试。",
  },
  en: {
    title: "Browser accounts",
    description: "Profiles keep website sign-ins separate. You can grant Agent access per profile.",
    profile: "Browser profiles", select: "Select profile", active: "In use", switch: "Switch to this profile",
    closeTabs: "Close all web tabs before switching profiles or clearing data for the active profile.",
    allowAgent: "Allow Agent to use this profile",
    clear: "Clear site data", confirmClear: "Confirm clear", cancel: "Cancel",
    clearDescription: (label: string) => `This clears site data for “${label}”, including sign-ins and local storage.`,
    cleared: "Site data cleared.",
    newProfile: "New profile", kind: "Profile type", name: "Profile name", create: "Create profile",
    kinds: { global: "Global", account: "Account", project: "Project", temporary: "Temporary" },
    kaggle: "Kaggle web and API verification", account: "Expected username", slug: "Competition slug", supportedSlugs: "Supported slugs",
    check: "Check Kaggle", web: "Current web account", api: "Local API account", entered: "Competition entry",
    webHint: "Open the personal menu (Your/My Profile) on the Kaggle web page before checking.",
    apiScope: "The API check uses only the official Kaggle authorization on this computer. Results clear after switching profiles or tabs, or navigating.",
    statuses: { match: "Match", mismatch: "Mismatch", unknown: "Unknown" },
    enteredYes: "Entered", enteredNo: "Not entered", checkedAt: "Checked at",
    operationFailed: "The account action did not finish. Try again.", checkUnavailable: "No result for the current page. Try again.",
  },
} as const;

type Props = {
  accounts: BrowserAccounts;
  hasTabs: boolean;
  pageLoading: boolean;
  lang: keyof typeof COPY;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus: (event: Event) => void;
  invoke: (operation: BrowserAccountOperation) => Promise<BrowserState | null>;
  kaggle: KaggleVerification | null;
  discardKaggle: () => void;
};

export function BrowserAccountsPanel({
  accounts, hasTabs, pageLoading, lang, open, onOpenChange, onCloseAutoFocus, invoke, kaggle, discardKaggle,
}: Props) {
  const copy = COPY[lang];
  const profileId = useId();
  const kindId = useId();
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [kind, setKind] = useState<typeof CREATE_KINDS[number]>("account");
  const [label, setLabel] = useState("");
  const [clearTarget, setClearTarget] = useState<BrowserProfile | null>(null);
  const [account, setAccount] = useState("");
  const [slug, setSlug] = useState("");
  const [pending, setPending] = useState<BrowserAccountOperation["operation"] | null>(null);
  const pendingRef = useRef(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const active = accounts.profiles.find(profile => profile.id === accounts.activeId);
  const selected = accounts.profiles.find(profile => profile.id === selectedId) ?? active;
  const confirming = accounts.profiles.find(profile => profile.id === clearTarget?.id);
  const busy = pending !== null;
  const canVerify = !pageLoading && Boolean(account.trim()) && SUPPORTED_KAGGLE_SLUGS.includes(slug.trim());
  const clearBlocked = hasTabs && confirming?.id === accounts.activeId;

  async function run(operation: BrowserAccountOperation) {
    if (pendingRef.current) return;
    pendingRef.current = true;
    setPending(operation.operation);
    setError("");
    setNotice("");
    try {
      const result = await invoke(operation);
      if (!result) {
        setError(operation.operation === "checkKaggle" ? copy.checkUnavailable : copy.operationFailed);
        return;
      }
      switch (operation.operation) {
        case "createProfile":
          setLabel("");
          break;
        case "switchProfile":
          setSelectedId(null);
          break;
        case "clearProfile":
          setClearTarget(null);
          setNotice(copy.cleared);
          break;
      }
    } finally {
      pendingRef.current = false;
      setPending(null);
    }
  }

  return (
    <VDialog open={open} onOpenChange={next => {
      if (!next && clearTarget) setClearTarget(null);
      onOpenChange(next);
    }} onCloseAutoFocus={onCloseAutoFocus}
      title={copy.title} description={copy.description} size="lg">
      <VStack className={styles.accountsStack}>
        <VSection title={copy.profile} meta={active && `${copy.active} · ${active.label}`}>
          <VFieldRow label={copy.select} htmlFor={profileId}>
            <VStringSelect id={profileId} ariaLabel={copy.select} value={selected?.id ?? ""}
              isDisabled={busy} onValueChange={setSelectedId}
              options={accounts.profiles.map(profile => ({
                value: profile.id, label: `${profile.label} · ${copy.kinds[profile.kind]}`,
              }))} />
          </VFieldRow>
          <VFieldRow label={copy.allowAgent}>
            <VSwitch aria-label={copy.allowAgent} isSelected={selected?.allowAgent ?? false} isDisabled={!selected || busy}
              onChange={allowed => selected && void run({ operation: "allowAgent", profileId: selected.id, allowed })} />
          </VFieldRow>
          <VActionGroup ariaLabel={copy.profile}>
            <VButton variant="secondary" isDisabled={!selected || selected.id === accounts.activeId || hasTabs || busy}
              onClick={() => selected && !hasTabs && void run({ operation: "switchProfile", profileId: selected.id })}>{copy.switch}</VButton>
            <VButton variant="secondary" isDisabled={!selected || busy || (hasTabs && selected.id === accounts.activeId)}
              onClick={() => { setError(""); setNotice(""); setClearTarget(selected ?? null); }}>{copy.clear}</VButton>
          </VActionGroup>
          {hasTabs ? <p>{copy.closeTabs}</p> : null}
        </VSection>

        <VSection title={copy.newProfile}>
          <form className={styles.accountsForm} onSubmit={event => {
            event.preventDefault();
            if (label.trim()) void run({ operation: "createProfile", kind, label: label.trim() });
          }}>
            <VFieldRow label={copy.kind} htmlFor={kindId}>
              <VStringSelect id={kindId} ariaLabel={copy.kind} value={kind} isDisabled={busy}
                options={CREATE_KINDS.map(value => ({ value, label: copy.kinds[value] }))}
                onValueChange={value => {
                  const next = CREATE_KINDS.find(kind => kind === value);
                  if (next) setKind(next);
                }} />
            </VFieldRow>
            <VFieldRow label={copy.name}>
              <VInput value={label} disabled={busy} onChange={event => setLabel(event.target.value)} />
            </VFieldRow>
            <VActionGroup ariaLabel={copy.newProfile}>
              <VButton type="submit" variant="secondary" isDisabled={busy || !label.trim()}>{copy.create}</VButton>
            </VActionGroup>
          </form>
        </VSection>

        <VSection title={copy.kaggle}>
          <p>{copy.webHint} {copy.apiScope}</p>
          <form className={styles.accountsForm} onSubmit={event => {
            event.preventDefault();
            if (canVerify) {
              void run({ operation: "checkKaggle", account: account.trim(), slug: slug.trim() });
            }
          }}>
            <VFieldRow label={copy.account}>
              <VInput value={account} autoComplete="off" spellCheck={false} disabled={busy}
                onChange={event => { discardKaggle(); setAccount(event.target.value); }} />
            </VFieldRow>
            <VFieldRow label={copy.slug} description={`${copy.supportedSlugs} · ${SUPPORTED_KAGGLE_SLUGS.join(", ")}`}>
              <VInput value={slug} autoComplete="off" spellCheck={false} disabled={busy}
                onChange={event => { discardKaggle(); setSlug(event.target.value); }} />
            </VFieldRow>
            <VActionGroup ariaLabel={copy.kaggle}>
              <VButton type="submit" isPending={pending === "checkKaggle"}
                isDisabled={busy || !canVerify}>{copy.check}</VButton>
            </VActionGroup>
          </form>
          {kaggle ? (
            <dl className={styles.kaggleDetails} aria-live="polite">
              <dt>{copy.web}</dt><dd>{copy.statuses[kaggle.web]}</dd>
              <dt>{copy.api}</dt><dd>{copy.statuses[kaggle.api]}</dd>
              <dt>{copy.entered}</dt><dd>{kaggle.entered === null ? copy.statuses.unknown : kaggle.entered ? copy.enteredYes : copy.enteredNo}</dd>
              <dt>{copy.checkedAt}</dt><dd><time dateTime={kaggle.checkedAt}>{new Date(kaggle.checkedAt).toLocaleString(lang === "zh" ? "zh-CN" : "en")}</time></dd>
            </dl>
          ) : null}
        </VSection>
        {error && !confirming ? <p role="alert">{error}</p> : null}
        {notice ? <p role="status">{notice}</p> : null}
      </VStack>
      <VConfirmDialog open={open && Boolean(confirming)} title={copy.clear} tone="danger"
        description={confirming ? copy.clearDescription(confirming.label) : undefined}
        confirmLabel={copy.confirmClear} cancelLabel={copy.cancel} confirmPending={pending === "clearProfile"} confirmDisabled={clearBlocked}
        onOpenChange={next => { if (!next && !pendingRef.current) { setClearTarget(null); setError(""); } }}
        onConfirm={() => confirming && !clearBlocked && void run({ operation: "clearProfile", profileId: confirming.id })}>
        {clearBlocked || (error && confirming) ? <p role="alert">{clearBlocked ? copy.closeTabs : error}</p> : null}
      </VConfirmDialog>
    </VDialog>
  );
}
