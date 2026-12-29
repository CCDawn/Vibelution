/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GenericTeamWorkspaceRoute } from "./GenericTeamWorkspaceRoute";

const routeMocks = vi.hoisted(() => ({
  catalog: vi.fn(),
  detail: vi.fn(),
  lastWorkspaceProps: null as Record<string, any> | null,
}));

vi.mock("@tanstack/react-query", () => ({ useQuery: (options: unknown) => routeMocks.detail(options) }));
vi.mock("../../../api/teams", () => ({ fetchTeam: vi.fn() }));
vi.mock("../../../app/pollingPolicy", () => ({ usePageVisibility: () => true }));
vi.mock("../useTeamsCatalogQueries", () => ({ useTeamsCatalogQueries: (options: unknown) => routeMocks.catalog(options) }));
vi.mock("../teamKindModel", () => ({ isChallengeCupResearchWorkflowTeam: () => false }));
vi.mock("../../../components/vui", async () => {
  const React = await import("react");
  return { VButton: ({ children, onClick }: { children?: React.ReactNode; onClick?: () => void }) => React.createElement("button", { onClick }, children) };
});
vi.mock("./WorkflowWorkspaceLoading", () => ({ WorkflowWorkspaceLoading: () => null }));
vi.mock("./GenericWorkflowWorkspace", async () => {
  const React = await import("react");
  return {
    GenericWorkflowWorkspace: (props: Record<string, any>) => {
      routeMocks.lastWorkspaceProps = props;
      return React.createElement("section", { "data-testid": "generic-workspace" },
        React.createElement("span", { "data-testid": "workspace-team" }, props.team?.teamId),
        React.createElement("button", { "data-testid": "open-research-ledger", onClick: props.onResearchLedger }, "科研账本"),
      );
    },
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const team = { teamId: "team-alpha", name: "Alpha Team", linkedChatRoomId: "room-alpha", members: [] };
let host: HTMLDivElement;
let root: Root;

function LocationProbe() {
  return <output data-testid="location">{useLocation().search}</output>;
}

function HistoryControls() {
  const navigate = useNavigate();
  return <><button type="button" data-testid="history-back" onClick={() => navigate(-1)}>后退</button><button type="button" data-testid="history-forward" onClick={() => navigate(1)}>前进</button></>;
}

async function mount(entry: string) {
  await act(async () => {
    root.render(<MemoryRouter initialEntries={[entry]}>
      <GenericTeamWorkspaceRoute legacy={<div data-testid="team-home-research">团队科研页</div>} />
      <LocationProbe />
      <HistoryControls />
    </MemoryRouter>);
  });
}

beforeEach(() => {
  routeMocks.lastWorkspaceProps = null;
  routeMocks.catalog.mockImplementation((options: { requestedTeamId?: string } = {}) => {
    const teamId = options.requestedTeamId || "";
    return {
      teamsQuery: { isError: false, isPending: false, data: null, error: null, refetch: vi.fn() },
      visibleTeams: teamId ? [{ teamId, name: team.name }] : [],
      requestedVisibleTeamId: teamId,
      requestedVisibleAgentTeamId: "",
      fallbackVisibleTeamId: "",
      activeAgentsById: new Map(),
    };
  });
  routeMocks.detail.mockReset();
  routeMocks.detail.mockImplementation(() => ({ data: team, isPending: false, isError: false, refetch: vi.fn() }));
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
});

describe("generic workflow workspace research ledger entry", () => {
  it("takes the Kaggle team switch directly to its own research view", async () => {
    await mount("/teams?team=team-alpha&teamWorkspace=flows&workflowId=old");
    await act(async () => routeMocks.lastWorkspaceProps?.onTeam("kaggle-research"));
    const params = new URLSearchParams(host.querySelector('[data-testid="location"]')!.textContent || "");
    expect(Object.fromEntries(params)).toEqual({teamId:"kaggle-research",teamView:"research"});
  });

  it("pushes the same team's research view without stale workflow focus and keeps back/forward history", async () => {
    const initial = "/teams?team=team-alpha&teamWorkspace=flows&workflowId=old-flow&workflowRunId=old-run&workflowWorkspace=legacy&researchView=workflow&teamConversationTeamId=old&teamConversation=member&teamMember=old&room=old-room&session=old-session&questionId=SCI-1&runId=run-1";
    await mount(initial);
    expect(host.querySelector('[data-testid="generic-workspace"]')).not.toBeNull();
    expect(routeMocks.lastWorkspaceProps?.team?.teamId).toBe("team-alpha");

    await act(async () => host.querySelector<HTMLButtonElement>('[data-testid="open-research-ledger"]')!.click());
    const researchParams = new URLSearchParams(host.querySelector('[data-testid="location"]')!.textContent || "");
    expect(Object.fromEntries(researchParams)).toEqual({
      team: "team-alpha", teamConversationTeamId: "team-alpha",
      teamConversation: "group", teamView: "research", researchPanel: "controls", room: "room-alpha",
    });
    expect(host.querySelector('[data-testid="team-home-research"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="generic-workspace"]')).toBeNull();

    await act(async () => host.querySelector<HTMLButtonElement>('[data-testid="history-back"]')!.click());
    expect(host.querySelector('[data-testid="generic-workspace"]')).not.toBeNull();
    expect(host.querySelector('[data-testid="location"]')?.textContent).toBe(initial.replace("/teams", ""));
    expect(routeMocks.lastWorkspaceProps?.team?.teamId).toBe("team-alpha");

    await act(async () => host.querySelector<HTMLButtonElement>('[data-testid="history-forward"]')!.click());
    expect(host.querySelector('[data-testid="team-home-research"]')).not.toBeNull();
    expect(new URLSearchParams(host.querySelector('[data-testid="location"]')?.textContent || "").get("teamView")).toBe("research");
  });
});
