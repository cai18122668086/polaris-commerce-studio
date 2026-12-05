import { notFound } from "next/navigation";
import { ReplicaGate, type ReplicaScreen } from "@/components/video-replica/replica-studio";

export const metadata = {
  title: "视频复刻",
  description: "极光商绘视频复刻工作台，上传参考视频，讨论方案，制作自己的版本。",
};

const screens = new Set(["projects", "materials", "batches", "help"]);
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

export default async function VideoReplicaPage({ params }: { params: Promise<{ screen?: string[] }> }) {
  const { screen = [] } = await params;
  if (screen.length === 0) return <ReplicaGate screen="home" />;
  if (screen.length === 1 && screens.has(screen[0])) return <ReplicaGate screen={screen[0] as ReplicaScreen} />;
  if (screen.length === 2 && screen[0] === "projects" && uuid.test(screen[1])) {
    return <ReplicaGate screen="project" projectId={screen[1]} />;
  }
  notFound();
}
