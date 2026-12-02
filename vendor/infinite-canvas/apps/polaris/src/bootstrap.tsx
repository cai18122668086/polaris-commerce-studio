import React from "react";
import { createRoot } from "react-dom/client";
import "@infinite-canvas/workbench/styles/app.css";
import "./polaris.css";
import { RouterProvider } from "react-router-dom";
import { AppProviders } from "@infinite-canvas/workbench/components/layout/app-providers";
import { NavigationContext } from "@infinite-canvas/workbench/constant/navigation-tools";
import { useThemeStore } from "@workbench/stores/use-theme-store";
import { router } from "./router";
import { notifyHost } from "./host";

useThemeStore.setState({ baseTheme: "light", theme: "light", appearance: null, selection: null });
document.body.style.fontFamily = '"PingFang SC","Microsoft YaHei","Helvetica Neue",sans-serif';

createRoot(document.getElementById("root")!).render(
    <React.StrictMode>
        <NavigationContext.Provider value={[]}>
            <AppProviders>
                <RouterProvider router={router} />
            </AppProviders>
        </NavigationContext.Provider>
    </React.StrictMode>,
);
notifyHost({ type: "polaris-canvas:ready" });
