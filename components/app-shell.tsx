"use client";

import { useRef, useState } from "react";
import { useWorkspace } from "@/features/workspaces/api/workspaces";
import { useCreditAccount } from "@/features/billing/api/credits";
import { TopNavigation } from "./top-navigation";
import { AuroraRail } from "./aurora/aurora-rail";
import { TaskDrawer } from "./task-drawer";
import { ProcessingConsentNotice } from "./auth/processing-consent";
import { AnnouncementPrompt } from "./announcement-prompt";
import { usePathname } from "next/navigation";
import { getFeatureById, getFeatureByRoute } from "@/lib/feature-registry";
import { CreationWorkspaceBar } from "./creation-workspace-bar";
import { CreditAccountHeader } from "@/features/billing/components/credit-account";

export function AppShell({
  children,
  flush = false,
  sidebar = true,
  featureId,
  topLead,
}: {
  children: React.ReactNode;
  topLead?: React.ReactNode;
  flush?: boolean;
  sidebar?: boolean;
  featureId?: string;
}) {
  const [taskOpen, setTaskOpen] = useState(false);
  const taskTriggerRef = useRef<HTMLButtonElement>(null);
  const pathname = usePathname();
  const { workspace } = useWorkspace();
  const credits = useCreditAccount(workspace?.id);
  const pilotAccount = pathname === "/account" && Boolean(credits.data?.enforcement_enabled);
  const feature = featureId ? getFeatureById(featureId) : getFeatureByRoute(pathname);
  const creationId = feature?.id ?? (pathname === "/inspiration" ? "inspiration" : undefined);
  const showSidebar = sidebar && !creationId;

  return (
    <div className={`app-shell${creationId ? " app-shell--creation" : ""}${pathname === "/" ? " app-shell--home" : ""}`} data-feature={creationId}>
      {pilotAccount ? <CreditAccountHeader /> : <TopNavigation
        compactAccountActions={Boolean(credits.data?.enforcement_enabled)}
        lead={topLead}
        onOpenTasks={() => setTaskOpen(true)}
        onOpenSidebar={() => undefined}
        showMenu={false}
        taskOpen={taskOpen}
        taskTriggerRef={taskTriggerRef}
      />}
      <AuroraRail />
      {creationId && <CreationWorkspaceBar key={creationId} featureId={creationId} />}
      <div className="app-shell__body">
        <main
          className={[
            "main-content",
            flush ? "main-content--flush" : "",
            !showSidebar ? "main-content--wide" : "",
          ]
            .filter(Boolean)
            .join(" ")}
        >
          {(pathname === "/assets" || pathname === "/inspiration") && <ProcessingConsentNotice />}
          {children}
        </main>
      </div>
      {!pilotAccount && <TaskDrawer
        open={taskOpen}
        onClose={() => setTaskOpen(false)}
        triggerRef={taskTriggerRef}
      />}
      {/* 置顶公告弹窗只给已登录用户；未登录访客在公告栏里仍能看到公告 */}
      {!pilotAccount && workspace && <AnnouncementPrompt />}
    </div>
  );
}

