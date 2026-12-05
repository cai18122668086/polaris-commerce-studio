import { createHashRouter, Navigate, Outlet } from "react-router-dom";
import CanvasProjectPage from "@infinite-canvas/workbench/pages/canvas/project";
import { PolarisLayout } from "./layout";
import NewCanvasPage from "./pages/new";
import BackToHost from "./pages/back";

// 哈希路由：静态文件挂在 /canvas-studio/ 下，不依赖服务器做单页回退
export const router = createHashRouter([
    {
        element: <PolarisLayout><Outlet /></PolarisLayout>,
        children: [
            { path: "/canvas/:id", element: <CanvasProjectPage /> },
            { path: "/new", element: <NewCanvasPage /> },
            { path: "/canvas", element: <BackToHost /> },
            { path: "/", element: <BackToHost /> },
            { path: "*", element: <Navigate to="/" replace /> },
        ],
    },
]);
