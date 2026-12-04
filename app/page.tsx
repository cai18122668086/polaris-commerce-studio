import { AppShell } from "@/components/app-shell";
import { AuroraHome } from "@/components/aurora/aurora-home";

export const metadata = {
  title: "首页",
};

export default function Home() {
  return (
    <AppShell sidebar={false}>
      <div className="tool-market-page">
        <AuroraHome />
      </div>
    </AppShell>
  );
}
