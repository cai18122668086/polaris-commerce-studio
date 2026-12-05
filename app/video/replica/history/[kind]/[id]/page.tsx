import { notFound } from "next/navigation";
import { ReferenceGate } from "@/components/ecom-reference/reference-gate";
import { isReferenceRecordId } from "@/features/video-replica/routes";

export const metadata = {
  title: "历史复刻记录",
};

export default async function ReplicaHistoryPage({
  params,
}: {
  params: Promise<{ kind: string; id: string }>;
}) {
  const { kind, id } = await params;
  if ((kind !== "project" && kind !== "analysis") || !isReferenceRecordId(id)) notFound();
  return <ReferenceGate target={{ kind, id }} />;
}
