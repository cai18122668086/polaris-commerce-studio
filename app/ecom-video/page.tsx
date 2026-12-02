import { EcomVideoGate } from "@/components/ecom-video/ecom-video-gate";

export const metadata = {
  title: "电商视频生成",
  description: "极光商绘电商视频生成：上传商品图或对标视频，AI 规划分镜并生成视频。",
};

export default function EcomVideoPage() {
  return <EcomVideoGate />;
}
