import { useEffect } from "react";
import { host, notifyHost } from "../host";

/** 画布列表在极光页面上；画布里的「返回列表」到这里后交还给父页面 */
export default function BackToHost() {
    useEffect(() => { notifyHost({ type: "polaris-canvas:back" }); }, []);
    return <div className="grid h-full place-items-center text-sm text-muted-foreground">
        {host.embedded ? "正在返回画布列表…" : "请从极光的「无限画布」页面打开画布。"}
    </div>;
}
