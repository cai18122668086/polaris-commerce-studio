import { workbenchViteConfig } from "../../packages/workbench/vite";

// 由极光主站同源提供：/canvas-studio/
process.env.VITE_BASE ||= "/canvas-studio/";
export default workbenchViteConfig(new URL("./", import.meta.url));
