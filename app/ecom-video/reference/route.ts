import { isReferenceRecordId, replicaHistoryPath, REPLICA_HOME } from "@/features/video-replica/routes";
import { withBasePath } from "@/lib/base-path";

export const dynamic = "force-dynamic";

export function GET(request: Request) {
  const { searchParams } = new URL(request.url);
  const project = searchParams.get("p");
  const analysis = searchParams.get("a");
  const destination = isReferenceRecordId(project)
    ? replicaHistoryPath({ kind: "project", id: project })
    : isReferenceRecordId(analysis)
      ? replicaHistoryPath({ kind: "analysis", id: analysis })
      : REPLICA_HOME;
  return new Response(null, { status: 307, headers: { Location: withBasePath(destination) } });
}
