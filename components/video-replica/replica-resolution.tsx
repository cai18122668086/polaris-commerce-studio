"use client";

import { useQuery } from "@tanstack/react-query";
import type { OutputResolution, ReplicaApi } from "@/features/video-replica/api";
import styles from "./replica-studio.module.css";

export const resolutionLabels: Record<OutputResolution, string> = {
  "720p": "720p", "1080p": "1080p", "2k": "2K", "4k": "4K",
};
const choices = Object.keys(resolutionLabels) as OutputResolution[];
const standard: OutputResolution[] = ["720p"];

export function useReplicaOutputResolutions(api: ReplicaApi, workspaceId: string, enabled: boolean) {
  const { data } = useQuery({
    queryKey: ["video-replica", workspaceId, "output-resolutions"],
    queryFn: api.outputResolutions,
    enabled,
  });
  return data ?? standard;
}

export function ReplicaResolutionSelect({ available, value, onChange, locked = false }: {
  available: OutputResolution[];
  value: OutputResolution;
  onChange: (value: OutputResolution) => void;
  locked?: boolean;
}) {
  return <div className={styles.resolution}>
    <label className={styles.field}>成片分辨率
      <select value={value} disabled={locked} onChange={event => onChange(event.target.value as OutputResolution)}>
        {choices.map(resolution => <option value={resolution} key={resolution} disabled={!locked && !available.includes(resolution)}>
          {resolutionLabels[resolution]}{resolution === "720p" ? "（标准）" : ""}
        </option>)}
      </select>
    </label>
  </div>;
}
