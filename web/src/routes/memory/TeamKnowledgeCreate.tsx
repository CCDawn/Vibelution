import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createTeamKnowledgeBase } from "../../api/knowledge";
import { queryKeys } from "../../api/queryKeys";
import { fetchTeam, listTeams } from "../../api/teams";
import type { Team, TeamKnowledgeBase } from "../../api/types";
import { VButton, VDialog, VNativeInput, VStringSelect } from "../../components/vui";
import styles from "./teamKnowledgeCatalog.styles";

type Props = {
  lang: "zh" | "en";
  onCreated: (agentId: string, base: TeamKnowledgeBase) => void;
};

export function TeamKnowledgeCreate(props: Props) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <VButton type="button" variant="secondary" onPress={() => setOpen(true)}>
        {props.lang === "zh" ? "新建团队知识库" : "New team library"}
      </VButton>
      {open ? <CreateDialog {...props} close={() => setOpen(false)} /> : null}
    </>
  );
}

export function eligibleTeamMembers(teamId: string, team?: Pick<Team, "teamId" | "status" | "members">) {
  if (!teamId || team?.teamId !== teamId || team.status !== "active") return [];
  return team.members.filter((member) => member.agentStatus === "active" && member.agentId);
}

function CreateDialog({ lang, onCreated, close }: Props & { close: () => void }) {
  const zh = lang === "zh";
  const [teamId, setTeamId] = useState("");
  const [agentId, setAgentId] = useState("");
  const [name, setName] = useState("");
  const client = useQueryClient();
  const teams = useQuery({
    queryKey: queryKeys.teams(),
    queryFn: ({ signal }) => listTeams({ signal }),
  });
  const roster = useQuery({
    queryKey: queryKeys.team(teamId),
    queryFn: ({ signal }) => fetchTeam(teamId, { signal, detail: "full" }),
    enabled: Boolean(teamId),
  });
  const activeTeams = teams.data?.teams.filter((team) => team.status === "active") ?? [];
  const members = eligibleTeamMembers(teamId, roster.data);
  const submitting = useRef(false);
  const create = useMutation({
    mutationFn: () => createTeamKnowledgeBase<TeamKnowledgeBase>(teamId, { name: name.trim(), actorAgentId: agentId }),
    onError: () => { submitting.current = false; },
    onSuccess: (base) => {
      void client.invalidateQueries({ queryKey: queryKeys.teamKnowledgeCatalog().slice(0, 2) });
      void client.invalidateQueries({ queryKey: queryKeys.team(teamId) });
      onCreated(agentId, base);
      close();
    },
  });
  const error = teams.error || roster.error;
  const loading = teams.isPending || (teamId && roster.isPending);
  const ready = !error && !loading && name.trim() && activeTeams.some((team) => team.teamId === teamId)
    && members.some((member) => member.agentId === agentId);
  const teamLabel = zh ? "所属团队" : "Team";
  const memberLabel = zh ? "创建成员" : "Create as";
  const nameLabel = zh ? "知识库名称" : "Library name";
  return (
    <VDialog
      open
      size="sm"
      title={zh ? "新建团队知识库" : "New team library"}
      description={zh ? "选择团队和其中一位成员。创建后会以该成员的身份打开知识库。" : "Choose a team and a member. The library will open as that member."}
      hideClose={create.isPending}
      onOpenChange={(open) => { if (!open && !create.isPending) close(); }}
      footer={(
        <>
          <VButton type="button" variant="secondary" isDisabled={create.isPending} onPress={close}>{zh ? "取消" : "Cancel"}</VButton>
          <VButton type="button" variant="primary" isDisabled={!ready || create.isPending} onPress={() => {
            if (!ready || submitting.current) return;
            submitting.current = true;
            create.mutate();
          }}>
            {create.isPending ? (zh ? "正在创建…" : "Creating…") : (zh ? "创建并打开" : "Create and open")}
          </VButton>
        </>
      )}
    >
      <div className={styles.notice}>
        <label className={styles.identityField}>
          {teamLabel}
          <VStringSelect ariaLabel={teamLabel} value={teamId} placeholder={zh ? "选择团队" : "Choose a team"}
            isDisabled={create.isPending || !activeTeams.length}
            options={activeTeams.map((team) => ({ value: team.teamId, label: team.name }))}
            onValueChange={(id) => { setTeamId(id); setAgentId(""); create.reset(); }} />
        </label>
        <label className={styles.identityField}>
          {memberLabel}
          <VStringSelect ariaLabel={memberLabel} value={agentId} placeholder={zh ? "选择团队成员" : "Choose a member"}
            isDisabled={create.isPending || !members.length}
            options={members.map((member) => ({ value: member.agentId, label: member.agentName || member.agentCode }))}
            onValueChange={(id) => { setAgentId(id); create.reset(); }} />
        </label>
        <label className={styles.identityField}>
          {nameLabel}
          <VNativeInput aria-label={nameLabel} value={name} maxLength={160} disabled={create.isPending}
            onChange={(event) => { setName(event.currentTarget.value); create.reset(); }} />
        </label>
        {error ? (
          <VButton type="button" variant="secondary" onPress={() => void (teams.error ? teams : roster).refetch()}>
            {zh ? "团队或成员加载失败，点击重试" : "Could not load teams or members. Retry"}
          </VButton>
        ) : loading ? <p role="status">{zh ? "正在加载…" : "Loading…"}</p>
          : !activeTeams.length ? <p role="status">{zh ? "请先在团队页创建团队并添加成员。" : "Create a team and add members on the Teams page first."}</p>
          : teamId && !members.length ? <p role="status">{zh ? "该团队暂无可用成员，请添加成员或更换团队。" : "Add an active member or select a different team."}</p> : null}
        {create.isError ? <p role="alert">{zh ? "创建失败，请确认成员权限和名称后重试。" : "Check membership and the name, then try again."} {create.error.message}</p> : null}
      </div>
    </VDialog>
  );
}
