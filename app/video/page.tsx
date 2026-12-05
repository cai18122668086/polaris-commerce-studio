import sources from "@/assets/video-showcase/sources.json";
import { VideoHubGate } from "@/components/ecom-video/ecom-video-gate";

export const metadata = {
  title: "视频创作",
  description: "极光商绘视频创作，支持数字人口播、电商视频生成和通用视频复刻。",
};

export default function VideoHubPage() {
  const assets = sources.map(({ id, duration_seconds, width, height, rendition_sha256 }) => ({
    id, duration_seconds, width, height, version: rendition_sha256.slice(0, 12),
  }));
  return <VideoHubGate assets={assets} />;
}
