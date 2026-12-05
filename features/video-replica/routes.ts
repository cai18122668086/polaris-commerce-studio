export const REPLICA_HOME = "/video/replica";

export type ReferenceTarget = { kind: "project" | "analysis"; id: string };

export function replicaHistoryPath({ kind, id }: ReferenceTarget) {
  return `${REPLICA_HOME}/history/${kind}/${encodeURIComponent(id)}`;
}

export function isReferenceRecordId(value: string | null): value is string {
  return value !== null && /^[a-z\d_-]{1,40}$/i.test(value);
}
