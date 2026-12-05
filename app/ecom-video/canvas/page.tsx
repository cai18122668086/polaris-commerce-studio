import { Suspense } from "react";
import { CanvasGate } from "@/components/canvas/canvas-gate";

export const metadata = {
  title: "无限画布",
  description: "极光商绘无限画布：文本、图片、视频节点连线，自由搭建电商视频工作流。",
};

export default function EcomCanvasPage() {
  return <Suspense><CanvasGate /></Suspense>;
}
