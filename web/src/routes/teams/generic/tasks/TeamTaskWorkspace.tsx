import styles from "./TeamTaskWorkspace.styles";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  GitBranch,
  History,
  ListChecks,
  Menu,
  MessageSquareText,
  Plus,
  SlidersHorizontal,
  Users,
  UsersRound,
} from "lucide-react";
import { VButton, VDenseOpsPage, VDialog, VListDetailPage, VNativeButton, VSelect } from "../../../../components/vui";
import { WORKBENCH_LAYOUT_IDS } from "../../../../components/layout/workbenchLayoutIds";
import type { Team } from "../../../../api/types";
import { kaggleTeamId } from "../../../../api/kaggle";
import { useShellI18n } from "../../../../i18n/useShellI18n";
import { TeamSettingsToolbarAction } from "../../TeamSettingsToolbarAction";
import { TeamCreateDialog } from "../../TeamCreateDialog";
import { useTeamCreateActions } from "../../useTeamCreateActions";
import type { useTeamsCatalogQueries } from "../../useTeamsCatalogQueries";
import { isReadOnlyTeam } from "../../teamSettingsModel";
import { workflowMembers } from "../workflowModel";
import { taskTeamParams, workflowTeamParams } from "../workspaceRouteModel";
import { compatible, initialFlow, kinds, memberIssue, quickId, taskKind, type Kind, type Drafts } from "./taskModel";
import { Composer, TaskHistory, type Actions, type View } from "./TaskComposer";
import { TaskDetail } from "./TaskDetail";
import { Assignment } from "./Assignment";
import { accent, control, heading, info, line, muted, primary } from "./task.styles";
import { IntentPicker } from "./TaskParts";
import { useTaskWorkspace } from "./useTaskWorkspace";

const menu = [
  { view: "start", label: "发起协作", icon: ListChecks },
  { view: "discussion", label: "团队讨论", icon: MessageSquareText },
  { view: "history", label: "任务记录", icon: History },
  { view: "members", label: "团队成员", icon: UsersRound },
  { view: "design", label: "流程与分工", icon: SlidersHorizontal },
] as const;
type Props = {
  team: Team;
  catalog: ReturnType<typeof useTeamsCatalogQueries>;
  drafts: Drafts;
  change: (kind: Kind, values: Record<string, string>) => void;
  discussion: () => void;
  research: () => void;
  records: () => void;
};
export function TeamTaskWorkspace({ team, catalog, drafts, change, discussion, research, records }: Props) {
  const { lang } = useShellI18n();
  const [params, setParams] = useSearchParams();
  const id = team.teamId;
  const workspace = useTaskWorkspace(id);
  const { tasks, busy } = workspace;
  const [create, setCreate] = useState(false),
    [drawer, setDrawer] = useState(false),
    [settings, setSettings] = useState(false);
  const creation = useTeamCreateActions();
  const [small, setSmall] = useState(() => window.matchMedia("(max-width: 820px)").matches);
  const main = useRef<HTMLDivElement>(null);
  const members = useMemo(() => workflowMembers(team), [team]);
  const selected = params.get("taskRun");
  const task = tasks.find((item) => item.id === selected);
  const route = menu.find((item) => item.view === params.get("taskView"))?.view;
  const view: View = selected ? "detail" : route && route !== "discussion" ? route : "start";
  const kind = kinds.find((key) => key === params.get("taskKind")) || "document";
  const base = useMemo(() => initialFlow(kind, members), [kind, members]);
  const flow = workspace.flows.find((f) => f.id === quickId(kind)) || base;
  const pending = tasks.filter((t) => t.status === "waiting").length;
  const active = useRef(false);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  useEffect(() => {
    const media = window.matchMedia("(max-width: 820px)");
    const update = () => {
      setSmall(media.matches);
      setDrawer(false);
    };
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  useEffect(() => {
    main.current?.scrollTo(0, 0);
  }, [view, id, selected, workspace.error]);
  function navigate(next: URLSearchParams, replace = false) {
    workspace.clearError();
    setDrawer(false);
    setParams(next, { replace });
  }
  function go(next: View | "discussion") {
    if (next === "discussion") {
      setDrawer(false);
      discussion();
      return;
    }
    navigate(taskTeamParams(id, next, kind));
  }
  function switchTeam(next: string) {
    navigate(next === kaggleTeamId ? new URLSearchParams({ teamId: next, teamView: "research" }) : taskTeamParams(next));
  }
  function open(key: string) {
    navigate(taskTeamParams(id, "detail", kind, key));
  }
  function advanced() {
    navigate(workflowTeamParams(params, id));
  }
  const actions: Actions = {
    kind,
    select: (k) => navigate(taskTeamParams(id, view, k), true),
    flow,
    members,
    go,
    busy,
    advanced,
    block: memberIssue(kind, members),
    setup: () => go("members"),
  };
  const options = catalog.visibleTeams.map((t) => ({ id: t.teamId, label: t.name }));
  const readonly = isReadOnlyTeam(team);
  function closeCreate() {
    setCreate(false);
    creation.reset();
  }
  async function start() {
    const result = await workspace.start(flow, drafts[kind] || {});
    if (result && active.current) {
      change(kind, {});
      open(result.id);
    }
  }
  const panel = () => {
    if (view === "members")
      return (
        <>
          <h1 className={heading}>团队成员</h1>
          <p className={styles.memberInfo + info}>
            {team.name} · {members.filter((m) => m.available).length} 位可用成员。
            {readonly ? "成员由系统管理。如需自由组队，请新建团队。" : "可在团队设置中添加成员、修改职责或关联群聊。"}
          </p>
          <div className={styles.members}>
            {members.map((m) => (
              <div className={styles.member + line} key={m.id}>
                <span className={styles.avatar + accent}>{m.initial}</span>
                <div>
                  <strong className={styles.memberName}>
                    {m.name}
                    {!m.available ? "（不可用）" : ""}
                  </strong>
                  <p className={info}>{m.detail}</p>
                </div>
              </div>
            ))}
          </div>
          <div className={styles.memberActions}>
            <VButton variant="primary" className={primary} onClick={() => setSettings(true)}>
              {!members.length && !readonly ? "添加成员" : "团队设置"}
            </VButton>
            <VButton className={control} onClick={() => go("start")}>
              返回发起协作
            </VButton>
          </div>
        </>
      );
    if (workspace.loading) return <p role="status">正在读取团队任务…</p>;
    if (workspace.readError)
      return (
        <div role="alert">
          <p>{workspace.readError}</p>
          <VButton onClick={workspace.reload}>重新读取</VButton>
        </div>
      );
    if (view === "history") return <TaskHistory tasks={tasks} open={open} go={go} />;
    if (view === "detail") {
      if (!task)
        return (
          <>
            <p>这条任务不在当前团队的近期记录中。</p>
            <VButton onClick={() => go("history")}>返回任务记录</VButton>
          </>
        );
      const original = taskKind(task.flow);
      return (
        <TaskDetail
          key={task.id}
          task={task}
          members={members}
          go={go}
          workspace={workspace}
          refill={
            original
              ? () => {
                  change(original, task.values);
                  navigate(taskTeamParams(id, "start", original));
                }
              : undefined
          }
        />
      );
    }
    if (!compatible(flow, base))
      return (
        <>
          <IntentPicker kind={kind} select={actions.select} />
          <p className={styles.members}>这个流程的步骤或输入已调整，请在高级流程中查看和运行。</p>
          <VButton onClick={advanced}>前往高级流程</VButton>
        </>
      );
    if (view === "design")
      return (
        <Assignment
          key={kind}
          {...actions}
          save={async (draft) => {
            if ((await workspace.save(draft)) && active.current) go("start");
          }}
        />
      );
    return (
      <Composer
        key={kind}
        {...actions}
        tasks={tasks}
        open={open}
        values={drafts[kind] || {}}
        change={(values) => change(kind, values)}
        start={() => void start()}
        discussion={discussion}
      />
    );
  };
  const picker = (
    <div className={styles.picker}>
      <span className={styles.pickerIcon + accent}>
        <Users size={18} />
      </span>
      <div className={styles.selectWrap}>
        <VSelect
          aria-label="切换团队"
          className={styles.select}
          options={options}
          selectedKey={id}
          onSelectionChange={(value) => value && switchTeam(String(value))}
        />
      </div>
    </div>
  );
  const rail = (
    <nav aria-label="团队导航" className={styles.rail}>
      {!small && <div className={styles.pickerWrap + line}>{picker}</div>}
      <div className={styles.menu}>
        {menu.map(({ view: key, label, icon: Icon }) => {
          const active = (view === "detail" ? "history" : view) === key;
          return (
            <VNativeButton
              key={key}
              aria-current={active ? "page" : undefined}
              onClick={() => go(key)}
              className={styles.menuItem + (active ? styles.selected + accent : muted + styles.hover)}
            >
              <Icon size={17} />
              {label}
              {key === "history" && !!pending && <span className={styles.badge}>{pending} 待确认</span>}
            </VNativeButton>
          );
        })}
      </div>
      <section className={styles.currentMembers + line}>
        <h2 className={styles.currentTitle + muted}>当前成员 · {members.length}</h2>
        {members.map((m) => (
          <VNativeButton key={m.id} onClick={() => go("members")} className={styles.person}>
            <span className={styles.initials + styles.tint + accent}>{m.initial}</span>
            <span className={styles.personName}>{m.name}</span>
          </VNativeButton>
        ))}
        {!members.length && !readonly && view !== "members" && (
          <VButton
            className={control}
            onClick={() => {
              setDrawer(false);
              setSettings(true);
            }}
          >
            添加成员
          </VButton>
        )}
      </section>
      <div className={styles.railFooter}>
        <VButton variant="ghost" className={control} onClick={advanced} icon={<GitBranch size={15} />}>
          高级流程
        </VButton>
        <div className={styles.more}>
          <VButton variant="ghost" onClick={records}>
            已有记录
          </VButton>
          <VButton variant="ghost" onClick={research}>
            科研账本
          </VButton>
        </div>
        <VButton
          className={styles.create + control}
          icon={<Plus size={16} />}
          onClick={() => {
            setDrawer(false);
            setCreate(true);
          }}
        >
          新建团队
        </VButton>
      </div>
    </nav>
  );
  const header = (
    <div className={styles.header + line}>
      {small ? (
        <>
          <VButton
            variant="ghost"
            aria-label="打开团队导航"
            className={styles.navButton}
            icon={<Menu size={20} />}
            onClick={() => setDrawer(true)}
          />
          {picker}
        </>
      ) : (
        <span className={styles.title}>{menu.find((m) => m.view === view)?.label || "任务详情"}</span>
      )}
      {small ? null : <span className={styles.count + muted}>{members.filter((m) => m.available).length} 位成员可用</span>}
    </div>
  );
  const body = (
    <div className={styles.panel}>
      {header}
      {small && (
        <div className={styles.tabs + line}>
          {menu.slice(0, 3).map((m) => (
            <VNativeButton
              key={m.view}
              onClick={() => go(m.view)}
              className={
                styles.tab +
                ((view === "detail" ? "history" : view) === m.view
                  ? styles.selectedTab + accent
                  : styles.inactiveTab + muted)
              }
            >
              {m.label}
              {m.view === "history" && pending > 0 && " (" + pending + ")"}
            </VNativeButton>
          ))}
        </div>
      )}
      <div tabIndex={-1} ref={main} className={styles.scroll}>
        <div key={id} className={styles.space}>
          {workspace.stale && !workspace.readError && (
            <div role="status" className={styles.stale}>
              暂时无法更新，以下为上次读取的任务。<VButton onClick={workspace.reload}>重新读取</VButton>
            </div>
          )}
          {workspace.error && (
            <div role="alert" className={styles.error}>
              {workspace.error}
              <VButton
                onClick={() => {
                  workspace.clearError();
                  workspace.reload();
                }}
              >
                重新读取
              </VButton>
            </div>
          )}
          {panel()}
        </div>
      </div>
    </div>
  );
  return (
    <>
      <div className={styles.shell} inert={busy || undefined} aria-busy={busy}>
        {small ? (
          <VDenseOpsPage hideHeader title="团队" ariaLabel="团队协作">
            {body}
          </VDenseOpsPage>
        ) : (
          <VListDetailPage
            title="团队"
            ariaLabel="团队协作"
            hideHeader
            layoutId={WORKBENCH_LAYOUT_IDS.teams}
            resize={{ sidebar: { minWidth: 208, defaultWidth: 232, maxWidth: 324 } }}
            list={rail}
            detail={body}
          />
        )}
      </div>
      <VDialog open={drawer} onOpenChange={setDrawer} title={team.name} description="团队导航和成员管理">
        {drawer && <div className={styles.drawer}>{rail}</div>}
      </VDialog>
      <TeamSettingsToolbarAction
        lang={lang}
        team={team}
        agents={catalog.activeAgents}
        teams={catalog.teams}
        agentsById={catalog.activeAgentsById}
        hideTrigger
        open={settings}
        onOpenChange={setSettings}
      />
      <TeamCreateDialog
        open={create}
        lang={lang}
        pending={creation.pending}
        errorMessage={creation.errorMessage}
        outcome={creation.outcome}
        onSubmit={creation.submit}
        onGoToTeam={() => {
          if (creation.outcome) switchTeam(creation.outcome.team.teamId);
          closeCreate();
        }}
        onClose={closeCreate}
      />
    </>
  );
}
