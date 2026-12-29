import { useState, type ReactNode } from "react";
import { Activity, ChevronRight, Users, type LucideIcon } from "lucide-react";
import { VButton, VDenseOpsPage, VDialog, VPanel, VStatusChip, type VStatusTone } from "../../components/vui";
import ResearchPeaks from "./ResearchPeaks";
import { ResearchTrend, type Trend } from "./ResearchTrend";
import s from "./ResearchDashboard.module.css";

export type ResearchMember = {
  id: string;
  name: string;
  icon: LucideIcon;
  status: string;
  tone: VStatusTone;
  note: string;
  detail?: string;
};

type Props = {
  zh: boolean;
  label: string;
  heading: ReactNode;
  meta: ReactNode;
  actions: ReactNode;
  progress?: ReactNode;
  trend: Trend;
  members: ResearchMember[];
  usage?: { label: string; used: number; limit: number };
  records?: ReactNode;
  aside?: ReactNode;
};

const colors = [s.blue, s.purple, s.orange, s.teal, s.pink];

function MemberList({ members, usage, zh }: Pick<Props, "members" | "usage" | "zh">) {
  const [selected, select] = useState<string>();
  const member = members.find(item => item.id === selected);
  const title = zh ? "智能体进展" : "Agent progress";
  return <VPanel className={s.card + " " + s.team} ariaLabel={title}>
    <div className={s.line}>
      <h2><Users/>{title}</h2>
      <span className={s.count}>{members.length}{zh ? " 位成员" : " members"}</span>
    </div>
    <ul className={s.people} aria-label={zh ? "团队进展" : "Team progress"}>
      {members.map(({ id, name, icon: Icon, tone, status, note }, i) =>
        <li key={id}>
          <VButton variant="ghost" contentLayout="plain" className={s.member} onPress={() => select(id)}>
            <span className={s.avatar + " " + colors[i % colors.length]}><Icon size={19}/></span>
            <span className={s.job}><strong>{name}</strong><small>{note}</small></span>
            {status && <VStatusChip tone={tone}>{status}</VStatusChip>}
            <ChevronRight size={15} className={s.arrow}/>
          </VButton>
        </li>)}
    </ul>
    {!members.length && <p className={s.count}>{zh ? "暂无成员" : "No members yet"}</p>}
    {usage && usage.limit > 0 && <div className={s.cost}>
      <span><Activity/>{usage.label}</span><b>{usage.used} <i>/ {usage.limit}</i></b>
      <progress aria-label={usage.label} max={usage.limit} value={usage.used}/>
    </div>}
    {member && <VDialog title={member.name} open onOpenChange={open => { if (!open) select(undefined); }}>
      {member.status && <VStatusChip tone={member.tone}>{member.status}</VStatusChip>}
      <p className={s.description}>{member.note}</p>
      {member.detail && <p className={s.description}>{member.detail}</p>}
    </VDialog>}
  </VPanel>;
}

// Presentation only. Query lifetimes, permissions and commands stay with the owning team route.
export function ResearchDashboard(props: Props) {
  const { zh, label, heading, meta, actions, progress, trend, members, usage, records, aside } = props;
  return <VDenseOpsPage hideHeader fill={false} ariaLabel={label} className={s.workspace} bodyClassName={s.body}>
    <header className={s.mast}>
      <ResearchPeaks/>
      <div className={s.intro}>
        <div className={s.title}>{heading}</div>
        <div className={s.meta}>{meta}</div>
        <div className={s.actions}>{actions}</div>
      </div>
    </header>
    {progress}
    <div className={s.layout}>
      <ResearchTrend data={trend} zh={zh}/>
      <MemberList members={members} usage={usage} zh={zh}/>
      {records && <div className={s.records}>{records}</div>}
      {aside && <div className={s.rail}>{aside}</div>}
    </div>
  </VDenseOpsPage>;
}
